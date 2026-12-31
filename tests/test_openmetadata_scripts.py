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
        import approved_wording
        import refresh
        import register_apis
        import register_reports
        import write_lake_manifest
    finally:
        sys.path.remove(str(OM_DIR))
    return SimpleNamespace(wording=approved_wording, refresh=refresh, apis=register_apis, reports=register_reports, manifest=write_lake_manifest)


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


def test_published_wording_is_listed_before_any_table_changes(scripts):
    conf = scripts.refresh.settings({}, {"OM_BOT_JWT": "jwt"}, {})
    def order(steps, ready=True):
        return [c[1] for c in scripts.refresh.commands(steps, conf, python="py", metadata="md", dbt_ready=ready)]
    assert order(["dbt", "bigquery", "apis"])[:3] == ["approved_wording.py", "register_apis.py", "ingest"]
    assert "approved_wording.py" not in order(["apis", "reports"]) + order(["bigquery"], ready=False)


def test_approved_wording_is_listed_before_the_ingestion_and_dbt_edges_pruned_after(scripts):
    conf = scripts.refresh.settings({}, {"OM_BOT_JWT": "jwt"}, {})
    run = scripts.refresh.commands(["dbt"], conf, python="py", metadata="md", dbt_ready=True)
    assert run == [["py", "approved_wording.py"], ["md", "ingest", "-c", "workflows/dbt.yaml"],
                   ["py", "refresh.py", "--after-dbt"], ["py", "classify_tests.py"]]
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


WORDING_MANIFEST = {
    "nodes": {
        "model.laps": {
            "resource_type": "model", "database": "p", "schema": "gold", "alias": "fact_laps", "description": "Laps\n",
            "original_file_path": "models/gold/fact_laps.sql", "patch_path": "f1data://models\\gold\\_gold.yml",
            "columns": {"merged": {"description": "New.\n"}, "improved_since": {"description": "Ann's, corrected."}, "reworded": {"description": "Old."},
                        "from_dbt": {"description": "Newer in the repo."}}},
        "test.x": {"resource_type": "test"},
    },
    "sources": {},
    "metrics": {"m": {"name": "net_places", "description": "Old.", "original_file_path": "models\\gold\\_gold.yml"}},
}


def _ingested(scripts, at=6_000_000):
    return scripts.wording.Ingested(at, {("f1data_bigquery.p.gold.fact_laps", "improved_since"): "Ann's."})


class WordingApi:
    """OpenMetadata after approvals: changeSummary says who last changed each description (2.1.2)."""

    def _call(self, method, path, body=None):
        assert method == "GET"
        if path.startswith("/v1/tables?databaseSchema=f1data_bigquery.p.gold&"):
            texts = {"merged": "New.", "improved_since": "Ann's.", "reworded": "Better.", "from_dbt": "Old.", "undescribed": "First words."}
            by = {"merged": "ann", "improved_since": "ann", "reworded": "ann", "from_dbt": "ingestion-bot", "undescribed": "bob", "dropped": "bob"}
            summary = {f"columns.{c}.description": {"changedBy": who, "changedAt": 5_000_000} for c, who in by.items()}
            summary["columns.reworded.tags"] = {"changedBy": "ann"}
            return {"data": [{"fullyQualifiedName": "f1data_bigquery.p.gold.fact_laps", "description": "Laps",
                              "columns": [{"name": c, "description": t} for c, t in texts.items()],
                              "changeDescription": {"changeSummary": summary}}]}
        if path.startswith("/v1/metrics?"):
            by_ann = {"changeSummary": {"description": {"changedBy": "ann"}}}
            return {"data": [{"name": "net_places", "description": "Better.", "changeDescription": by_ann},
                             {"name": "untouched", "description": "x"}]}
        assert path.startswith("/v1/tasks?status=Approved&")
        laps = {"type": "table", "fullyQualifiedName": "f1data_bigquery.p.gold.fact_laps"}
        return {"data": [
            {"type": "RequestApproval", "about": laps, "createdBy": {"name": "ann"}, "comments": [{"message": "Asked: x?"}],
             "resolution": {"resolvedAt": 5_000_200}},
            {"type": "RequestApproval", "about": laps, "createdBy": {"name": "ann"}, "comments": [{"message": "Long ago"}],
             "resolution": {"resolvedAt": 1_000_000}},
            {"type": "RequestApproval", "about": laps, "createdBy": {"name": "ann"}, "comments": [{"message": "Just before"}],
             "resolution": {"resolvedAt": 4_996_000}},
            {"type": "RequestApproval", "about": {"type": "glossaryTerm", "fullyQualifiedName": "g.t"}},
        ]}


def test_only_peoples_wording_that_dbt_lacks_is_listed(scripts):
    laps = "f1data_bigquery.p.gold.fact_laps"
    found = scripts.wording.unmerged(WordingApi(), WORDING_MANIFEST, _ingested(scripts))
    assert [(w.entity, w.column, w.text, w.by, *w.dbt) for w in found] == [
        (laps, "reworded", "Better.", "ann", "models/gold/_gold.yml", "Old."),
        (laps, "undescribed", "First words.", "bob", "models/gold/_gold.yml", ""),
        ("net_places", None, "Better.", "ann", "models/gold/_gold.yml", "Old."),
    ]


def test_an_old_text_published_again_after_the_ingestion_counts(scripts):
    found = scripts.wording.unmerged(WordingApi(), WORDING_MANIFEST, _ingested(scripts, at=4_000_000))
    assert "improved_since" in [w.column for w in found]


def test_the_question_is_shown_with_the_wording_it_led_to(scripts):
    api = WordingApi()
    approved = scripts.wording.suggestions(api, "Approved")
    assert {a["entity"] for a in approved} == {"f1data_bigquery.p.gold.fact_laps"}
    text = scripts.wording.report(
        scripts.wording.unmerged(api, WORDING_MANIFEST, _ingested(scripts)), approved, [])
    assert text.count("comment: Asked: x?") == 1  # ann's column, not bob's or the metric
    assert "Long ago" not in text and "Just before" not in text
    assert "file: dbt/models/gold/_gold.yml" in text and text.endswith("waiting for approval: 0")


def test_what_dbt_ingested_is_remembered(scripts, tmp_path):
    path = tmp_path / "generated" / "d.json"
    assert scripts.wording.load_ingested(path) == (0, {})
    scripts.wording.save_ingested(WORDING_MANIFEST, path)
    ingested = scripts.wording.load_ingested(path).texts
    assert ingested["f1data_bigquery.p.gold.fact_laps", "merged"] == "New." and ingested["net_places", None] == "Old."


def test_changed_source_descriptions_are_pushed(scripts):
    sent = []

    class Api:
        def _call(self, method, path, body=None):
            if method == "PATCH":
                sent.append((path, body))
                return {}
            return {"data": [{"id": "t", "fullyQualifiedName": "f1data_bigquery.p.bronze.openf1__laps", "description": "Laps", "columns": [
                {"name": "own"}, {"name": "a", "description": "Theirs."}, {"name": "b"}]}]}

    source = {"resource_type": "source", "database": "p", "schema": "bronze", "identifier": "openf1__laps",
              "description": "Laps\n", "original_file_path": "models/staging/_sources.yml",
              "columns": {"a": {"description": "Ours."}, "b": {"description": "New."}, "own": {"description": ""}}}
    assert len(scripts.refresh.sync_source_descriptions(Api(), {"sources": {"s": source}})) == 1
    assert sent == [("/v1/tables/t", [{"op": "replace", "path": "/columns/1/description", "value": "Ours."},
                                      {"op": "add", "path": "/columns/2/description", "value": "New."}])]


def test_an_approval_team_without_members_is_noticed(scripts):
    def noticed(users):
        return scripts.wording.without_approvers(SimpleNamespace(_call=lambda *a: {"users": users}))
    assert noticed([]) and noticed([{"id": "x", "deleted": True}]) and not noticed([{"id": "x"}])


def test_encoded_descriptions_count_as_the_text_that_was_written(scripts):
    # How OpenMetadata 2.1.2 returns a description with "<" in it.
    stored, written = "A lap&#39;s time, if &lt;&#61; 107% &amp; clean", "A lap's time, if <= 107% & clean\n"
    by_ann = {"changeSummary": {"description": {"changedBy": "ann"}}}

    class Api:
        def _call(self, method, path, body=None):
            assert method == "GET", "nothing to change"
            table = {"id": "t", "fullyQualifiedName": "f1data_bigquery.p.bronze.laps", "description": stored,
                     "changeDescription": by_ann}
            metric = {"id": "m", "name": "pace", "displayName": "Pace", "description": stored, "changeDescription": by_ann}
            return {"data": [metric if path.startswith("/v1/metrics") else table]}

    source = {"resource_type": "source", "database": "p", "schema": "bronze", "identifier": "laps",
              "description": written, "original_file_path": "s.yml", "columns": {}}
    metric = {"name": "pace", "label": "Pace", "description": written, "original_file_path": "g.yml"}
    manifest = {"nodes": {}, "sources": {"s": source}, "metrics": {"m": metric}}
    assert scripts.wording.unmerged(Api(), manifest, scripts.wording.Ingested(0, {})) == []
    assert scripts.refresh.sync_source_descriptions(Api(), manifest) == []
    assert scripts.refresh.sync_metrics(Api(), manifest) == ([], [])
    source["description"] = metric["description"] = "Other."
    assert {w.text for w in scripts.wording.unmerged(Api(), manifest, scripts.wording.Ingested(0, {}))} == {written.strip()}
