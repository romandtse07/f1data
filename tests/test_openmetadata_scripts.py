"""openmetadata/'s scripts, offline: what they would send and run."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


OM_DIR = Path(__file__).parents[1] / "openmetadata"


@pytest.fixture(scope="module")
def scripts():
    sys.path.insert(0, str(OM_DIR))
    try:
        import refresh
        import register_apis
        import register_reports
        import write_lake_manifest
    finally:
        sys.path.remove(str(OM_DIR))
    return SimpleNamespace(refresh=refresh, apis=register_apis, reports=register_reports, manifest=write_lake_manifest)


def test_manifest_from_a_gcloud_listing(scripts, tmp_path):
    listing = [
        "gs://bkt/openf1/laps/year=2024/session_key=9472/part-0.parquet\n",
        "gs://bkt/fia/regulations/year=2024/sporting.pdf\n",
        "gs://bkt/openf1/laps/\n",
        "\n",
    ]
    out = tmp_path / "generated" / "manifest.json"
    empty = scripts.manifest.write_manifest(listing, "bkt", out)
    entries = json.loads(out.read_text())["entries"]
    assert [e["dataPath"] for e in entries] == ["openf1/laps", "fia/documents", "fia/regulations", "formula1/race_reports"]
    assert "openf1/laps" not in empty and "openf1/drivers" in empty


def test_manifest_refuses_objects_from_another_bucket(scripts, tmp_path):
    with pytest.raises(ValueError, match="outside"):
        scripts.manifest.write_manifest(["gs://other/openf1/laps/year=2024/part-0.parquet"], "bkt", tmp_path / "m.json")


@pytest.mark.parametrize("workflow", sorted((OM_DIR / "workflows").glob("*.yaml")), ids=lambda p: p.name)
def test_workflow_templates_have_no_single_quotes(workflow):
    # metadata ingest fills ${VARS} with os.path.expandvars, which on Windows skips quoted text.
    assert "'" not in workflow.read_text(encoding="utf-8")


def test_register_apis_puts_services_then_collections_then_endpoints(scripts):
    from f1data.openmetadata import ApiEndpoint

    calls = scripts.apis.requests({"openf1": (ApiEndpoint("openf1", "laps", "https://api.openf1.org/v1/laps"),)})
    assert [(path, body["name"]) for path, body in calls] == [
        ("/v1/services/apiServices", "openf1_api"),
        ("/v1/apiCollections", "endpoints"),
        ("/v1/apiEndpoints", "laps"),
    ]
    assert calls[1][1]["service"] == "openf1_api"
    assert calls[2][1] | {} == {"name": "laps", "apiCollection": "openf1_api.endpoints",
                                "endpointURL": "https://api.openf1.org/v1/laps", "requestMethod": "GET"}


def test_the_data_product_has_every_gold_table(scripts):
    assert set(scripts.reports.GOLD_TABLES) == {p.stem for p in (OM_DIR.parent / "dbt" / "models" / "gold").glob("*.sql")}


def test_reports_are_created_before_tables_are_attached(scripts):
    sent = []

    class Api:
        def entity_id(self, ref):
            return ref.fqn.rpartition(".")[2]

        def put(self, path, body):
            sent.append((path, body))
            return {"status": "success"} if path.endswith("/assets/add") else {"id": "i", **body}

        def _call(self, method, path, body=None):
            return {"data": [{"id": "m1", "name": "net_places"}, {"id": "m2", "name": "by_hand"}]}

    assert scripts.reports.register(Api(), "proj") == 1
    paths = [path for path, _ in sent]
    assert paths[:2] == ["/v1/domains", "/v1/dataProducts"]
    # a data product refuses tables outside its domain
    assert paths.index("/v1/domains/formula1/assets/add") < paths.index("/v1/dataProducts/race_reports/assets/add")
    assets = dict(sent)["/v1/dataProducts/race_reports/assets/add"]["assets"]
    assert {"id": "dim_date", "type": "table"} in assets
    assert [a for a in assets if a["type"] == "metric"] == [{"id": "m1", "type": "metric"}]


def test_a_changed_description_is_patched_where_put_keeps_the_old_one(scripts):
    patched = []

    class Api:
        def entity_id(self, ref):
            return "t"

        def put(self, path, body):
            if path.endswith("/assets/add"):
                return {"status": "success"}
            kept = "old text" if body["name"] == "race_reports" else body["description"]
            return {"id": body["name"], "description": kept}

        def _call(self, method, path, body=None):
            if method == "GET":
                return {"data": []}
            patched.append((method, path, body))

    scripts.reports.register(Api(), "proj")
    wanted = dict(scripts.reports.entity_requests())["/v1/dataProducts"]["description"]
    assert patched == [("PATCH", "/v1/dataProducts/race_reports", [{"op": "replace", "path": "/description", "value": wanted}])]


def test_reports_need_the_gold_tables_ingested(scripts):
    class Api:
        def entity_id(self, ref):
            return None

    with pytest.raises(LookupError, match="bigquery step"):
        scripts.reports.register(Api(), "proj")


def test_refresh_settings_later_sources_win(scripts):
    conf = scripts.refresh.settings(
        {"LAKE_BUCKET": "from-env", "UNRELATED": "x"}, {"OM_BOT_JWT": "jwt", "LAKE_BUCKET": "from-file"},
        {"raw_bucket": "from-tofu", "project_id": "proj"},
    )
    assert conf["LAKE_BUCKET"] == "from-env"
    assert conf["GCP_PROJECT"] == conf["GOOGLE_CLOUD_PROJECT"] == "proj"
    assert conf["OM_BOT_JWT"] == "jwt" and "UNRELATED" not in conf


def test_refresh_reports_what_a_step_lacks(scripts):
    conf = scripts.refresh.settings({}, {}, {})
    assert scripts.refresh.missing(["lake"], conf) == ["GCP_PROJECT", "LAKE_BUCKET", "OM_BOT_JWT", "OM_SERVICE_ACCOUNT"]


def test_refresh_runs_steps_in_lineage_order_and_keeps_secrets_off_the_command_line(scripts):
    conf = scripts.refresh.settings({}, {"OM_BOT_JWT": "secret-jwt"}, {
        "raw_bucket": "bkt", "project_id": "proj", "bronze_location": "EU", "openmetadata_sa_email": "sa"})
    run = scripts.refresh.commands(["airflow", "apis", "dbt"], conf, python="py", metadata="md", dbt_ready=False)
    # apis before airflow; dbt skipped; the workflow started without running, then the DAG edges
    # cleared once and drawn again
    assert [c[1:3] for c in run] == [
        ["register_apis.py"], ["run", "--rm"], ["refresh.py", "--clear-dag-lineage"], ["run", "--rm"]]
    preflight, docker = run[1], run[3]
    assert preflight[-2:] == ["preflight.py", "workflows/airflow.yaml"]
    assert preflight[preflight.index("--entrypoint") + 1] == "python"
    assert [x for x in preflight if x.startswith("AIRFLOW_DB")] == [x for x in docker if x.startswith("AIRFLOW_DB")]
    assert docker[-3:] == ["ingest", "-c", "workflows/airflow.yaml"]
    assert "secret-jwt" not in " ".join(docker) and ["-e", "OM_BOT_JWT"] == docker[docker.index("OM_BOT_JWT") - 1:][:2]
    assert "OM_HOST_PORT=http://host.docker.internal:8585/api" in docker
    assert "AIRFLOW_HOST_PORT=http://localhost:8080" in docker


def test_refresh_takes_the_token_from_the_environment_without_an_env_file(scripts):
    assert scripts.refresh.settings({"OM_BOT_JWT": "jwt"}, {}, {})["OM_BOT_JWT"] == "jwt"


def test_dbt_edges_are_pruned_and_tests_classified_only_after_the_ingestion(scripts):
    conf = scripts.refresh.settings({}, {"OM_BOT_JWT": "jwt"}, {})
    run = scripts.refresh.commands(["dbt"], conf, python="py", metadata="md", dbt_ready=True)
    assert run == [["md", "ingest", "-c", "workflows/dbt.yaml"], ["py", "refresh.py", "--after-dbt"],
                   ["py", "classify_tests.py"]]
    assert scripts.refresh.commands(["dbt"], conf, python="py", metadata="md", dbt_ready=False) == []


def test_prune_dbt_lineage_deletes_only_dbts_outdated_edges(scripts):
    import urllib.error

    def edge(source, target, drawn_by="DbtLineage"):
        return {"fromEntity": source, "toEntity": target, "lineageDetails": {"source": drawn_by}}

    upstream = {
        "model": [edge("kept", "model"), edge("old", "model"), edge("dag", "model", "PipelineLineage"),
                  {"fromEntity": "hand", "toEntity": "model"}],
        "retired": [edge("kept", "retired")],  # still in BigQuery, no model builds it
    }
    deleted = []

    class Api:
        def _call(self, method, path, body=None):
            if path == "/v1/tables?databaseSchema=bq.p.silver&limit=1000":
                return {"data": [{"id": i, "fullyQualifiedName": f"bq.p.silver.{i}"} for i in upstream]}
            if method == "DELETE":
                deleted.append(path)
                if "/old/" in path:  # gone meanwhile: not an error
                    raise urllib.error.HTTPError(path, 404, "Lineage edge not found", None, None)
                return {}
            nodes = [{"id": i, "fullyQualifiedName": f"bq.p.silver.{i}"} for i in ("kept", "old", "dag", "hand")]
            return {"nodes": nodes, "upstreamEdges": upstream[path.split("/")[4].split("?")[0]]}

    pruned = scripts.refresh.prune_dbt_lineage(Api(), {"bq.p.silver.model": {"bq.p.silver.kept"}})
    assert pruned == [("bq.p.silver.old", "bq.p.silver.model"), ("bq.p.silver.kept", "bq.p.silver.retired")]
    assert deleted == ["/v1/lineage/table/old/table/model", "/v1/lineage/table/kept/table/retired"]


def test_changed_metric_descriptions_reach_openmetadata_and_the_rest_is_listed(scripts):
    stored = [{"id": "1", "name": "same", "displayName": "Same", "description": "a"},
              {"id": "2", "name": "changed", "displayName": "Old", "description": "old"},
              {"id": "3", "name": "empty", "displayName": "empty"}, {"id": "4", "name": "by_hand", "description": "x"}]
    sent = []

    class Api:
        def _call(self, method, path, body=None):
            if method == "GET":
                return {"data": stored}
            sent.append((method, path, body))

    metrics = [("same", "Same", "a\n"), ("changed", "New", "new\n"), ("empty", None, "b")]
    manifest = {"metrics": {n: {"name": n, "label": label, "description": d} for n, label, d in metrics}}
    assert scripts.refresh.sync_metrics(Api(), manifest) == (
        ["changed", "empty"], ["changed: rename to 'New'", "by_hand: not in dbt, delete it if it was"])
    assert sent == [
        ("PATCH", "/v1/metrics/2", [{"op": "replace", "path": "/description", "value": "new"}]),
        ("PATCH", "/v1/metrics/3", [{"op": "add", "path": "/description", "value": "b"}]),
    ]


def test_clear_dag_lineage_deletes_each_dags_edges_once(scripts):
    sent = []

    class Api:
        def _call(self, method, path, body=None):
            sent.append((method, path))
            return {"data": [{"id": "p1"}, {"id": "p2"}]} if method == "GET" else {}

    assert scripts.refresh.clear_dag_lineage(Api()) == 2
    assert sent == [
        ("GET", "/v1/pipelines?service=f1data_airflow&limit=1000"),
        ("DELETE", "/v1/lineage/pipeline/p1/type/PipelineLineage"),
        ("DELETE", "/v1/lineage/pipeline/p2/type/PipelineLineage"),
    ]
