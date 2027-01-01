"""openmetadata/'s scripts, offline: what they would send and run."""

import json
import sys
import urllib.error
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
        import suggestions
        import write_lake_manifest
    finally:
        sys.path.remove(str(OM_DIR))
    return SimpleNamespace(suggestions=suggestions, wording=approved_wording, refresh=refresh, apis=register_apis, reports=register_reports, manifest=write_lake_manifest)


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
            {"type": "DescriptionUpdate", "about": laps, "createdBy": {"name": "bob"}},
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


LAPS = "f1data_bigquery.p.gold.fact_laps"
SUGGESTION_MANIFEST = {
    "nodes": {"m": {"resource_type": "model", "name": "fact_laps", "database": "p", "schema": "gold", "alias": "fact_laps",
                    "description": "Laps", "original_file_path": "x.sql", "patch_path": "f1data://models\\gold\\_gold.yml",
                    "columns": {"a": {"description": "Old."}}}},
    "sources": {},
    "metrics": {"m": {"name": "pace", "description": "Pace.", "original_file_path": "models/gold/_gold.yml"}},
}
MAIN_YML = """
models:
  - name: other
    columns: [{name: a, description: Not this one.}]
  - name: fact_laps
    description: >
      Laps, in two
      lines.
    columns: [{name: a, description: Merged.}]
    metrics:
      - name: pace
        description: |
          Faster
          <= slower.
"""


def _suggestion(scripts, entity, changes, other=()):
    changes = [scripts.suggestions.Change(*c) for c in changes]
    return scripts.suggestions.Suggestion("TASK-1", "t", entity, "ann", 1, changes, list(other), False, [])


def test_a_suggestion_is_read_from_its_change_request(scripts):
    def columns(a, tags=()):
        return json.dumps([{"name": "a", "description": a, "tags": list(tags)}, {"name": "b"}])

    ops = [{"field": "columns", "baseValue": columns("Old."), "value": columns("If &lt;&#61; 3.")},
           {"field": "description", "value": json.dumps("New.")}]
    changes, other = scripts.suggestions.proposed(ops)
    assert changes == [("a", "Old.", "If <= 3."), (None, "", "New.")] and other == []
    _, other = scripts.suggestions.proposed([{"field": "columns", "baseValue": columns("x"), "value": columns("x", ["PII"])}])
    assert other == ["tags of column a"]


def test_only_text_that_is_on_main_word_for_word_can_be_approved(scripts):
    asked = []

    def not_merged(entity, changes, other=()):
        def read(path):
            asked.append(path)
            return MAIN_YML
        return scripts.suggestions.not_merged(_suggestion(scripts, entity, changes, other), SUGGESTION_MANIFEST, read)

    assert not_merged(LAPS, [(None, "Laps", "Laps, in two lines."), ("a", "Old.", "Merged.")]) == []
    assert not_merged("pace", [(None, "Pace.", "Faster <= slower.")]) == []
    assert set(asked) == {"dbt/models/gold/_gold.yml"}
    assert not_merged(LAPS, [("a", "Old.", "Merged, nearly.")])
    assert not_merged(LAPS, [("a", "Old.", "Not this one.")])  # another model's column
    assert not_merged(LAPS, [("b", "", "x")]) and not_merged("bq.p.gold.unknown", [(None, "", "x")])
    assert not_merged(LAPS, [("a", "Old.", "Merged.")], ["tags of column a"])
    assert not_merged(LAPS, [])


def test_an_unmerged_or_unreadable_file_approves_nothing(scripts):
    s = _suggestion(scripts, LAPS, [("a", "Old.", "")])
    assert scripts.suggestions.not_merged(s, SUGGESTION_MANIFEST, lambda path: "")


def test_a_seed_without_a_yml_is_not_read_as_one(scripts):
    seed = {"resource_type": "seed", "name": "codes", "database": "p", "schema": "silver", "alias": "codes",
            "original_file_path": "seeds/codes.csv", "columns": {}}
    manifest = {"nodes": {"s": seed}, "sources": {}, "metrics": {}}
    s = _suggestion(scripts, "f1data_bigquery.p.silver.codes", [(None, "", "Codes.")])
    assert scripts.suggestions.not_merged(s, manifest, lambda path: "code,text\nA,x: y: z")
    assert "no yml describes it" in scripts.suggestions.report([s], manifest)


def test_one_unreadable_task_does_not_hide_the_others(scripts):
    def task(number, about, request):
        return {"taskId": f"TASK-{number}", "id": str(number), "type": "RequestApproval", "about": about,
                "payload": {"changeRequestId": request}}

    class Api:
        def _call(self, method, path):
            if path.startswith("/v1/tasks?"):
                table = {"type": "table", "fullyQualifiedName": LAPS}
                return {"data": [task(1, None, "ok"), task(2, table, "gone"), task(3, table, "ok"),
                                 {"taskId": "TASK-4", "type": "TestCaseResolution", "category": "Incident"},
                                 {"taskId": "TASK-5", "type": "CustomTask", "category": "Custom", "about": None,
                                  "displayName": "Tyre temperatures", "description": "If &lt; 3.",
                                  "createdBy": {"name": "ann"}},
                                 {"taskId": "TASK-6", "type": "DescriptionUpdate", "category": "MetadataUpdate",
                                  "about": table, "payload": {"fieldPath": "columns.a.tags", "suggestedValue": "Better."}}]}
            if path.endswith("/gone"):
                raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
            return {"requestedBy": "ann", "activeRevisionNumber": 1,
                    "activeRevision": {"ops": [{"field": "description", "value": '"New."'}]}}

    found, requests, unreadable = scripts.suggestions.open_suggestions(Api())
    assert [(r.task, r.about, r.by) for r in requests] == [("TASK-5", None, "ann"), ("TASK-6", LAPS, "?")]
    assert [s.task for s in found] == ["TASK-3"]
    assert [line.split(":")[0] for line in unreadable] == ["TASK-1", "TASK-2"]
    text = scripts.suggestions.report(found, SUGGESTION_MANIFEST, requests, unreadable)
    for part in ("TASK-2", "Tyre temperatures", "If < 3.", "Better."):
        assert part in text


def test_each_kind_of_task_only_takes_its_own_action(scripts):
    refused = scripts.suggestions.wrong_action
    change = {"type": "RequestApproval", "category": "Approval", "payload": {"changeRequestId": "c"},
              "about": {"type": "table", "fullyQualifiedName": LAPS}}
    asked = {"type": "CustomTask", "category": "Custom"}
    table = change["about"]
    form = {"type": "DescriptionUpdate", "category": "MetadataUpdate", "about": table,
            "payload": {"fieldPath": "description", "newDescription": "x"}}
    tags = {"type": "TagUpdate", "category": "MetadataUpdate", "about": table}
    failed_test = {"type": "TestCaseResolution", "category": "Incident"}
    for task in (change, asked, form):
        assert refused(task, "approve") is None and refused(task, "reject") is None
    assert refused(tags, "approve") and refused(tags, "cancel") is None  # approving it would apply the tags
    assert refused(change, "cancel") and refused(form, "cancel") is None and refused(asked, "cancel") is None
    assert refused(failed_test, "reject") and refused(change | {"about": None}, "reject")


def test_a_form_is_wording_when_it_describes_a_table_column_or_metric(scripts):
    def form(path, about="table"):
        return {"taskId": "TASK-1", "id": "1", "type": "DescriptionUpdate", "category": "MetadataUpdate",
                "about": {"type": about, "name": "n", "fullyQualifiedName": LAPS}, "createdBy": {"name": "ann"},
                "payload": {"fieldPath": path, "currentDescription": "Old.", "newDescription": "Merged."}}

    assert scripts.suggestions.form_change(form("description")) == (None, "Old.", "Merged.")
    assert scripts.suggestions.form_change(form("columns.a.description")).column == "a"
    assert scripts.suggestions.form_change(form('columns."a.b".description')).column == "a.b"
    assert scripts.suggestions.form_change(form("columns.a.tags")) is None
    assert scripts.suggestions.form_change(form("description", "topic")) is None
    s = scripts.suggestions.suggestion(None, form("columns.a.description"))
    assert s.form and scripts.suggestions.not_merged(s, SUGGESTION_MANIFEST, lambda path: MAIN_YML) == []
    s = scripts.suggestions.suggestion(None, form("description"))
    assert scripts.suggestions.not_merged(s, SUGGESTION_MANIFEST, lambda path: MAIN_YML)


def test_a_forms_text_is_published_on_its_own_column_and_only_the_reviewers_leftover_withdrawn(scripts):
    sent = []

    class Api:
        def _call(self, method, path, body=None):
            if method == "GET":
                return {"columns": [{"name": "b"}, {"name": "a"}],
                        "data": [{"id": "mine", "requestedBy": "wording-reviewer", "activeRevisionNumber": 2},
                                 {"id": "theirs", "requestedBy": "ann"}]}
            sent.append((method, path, body))

    about = {"type": "table", "id": "t"}
    scripts.suggestions.publish(Api(), about, scripts.suggestions.Change("a", "", "New."))
    scripts.suggestions.withdraw_own(Api(), about)
    assert sent[0] == ("PATCH", "/v1/tables/t", [{"op": "add", "path": "/columns/1/description", "value": "New."}])
    assert [path for _, path, _ in sent[1:]] == ["/v1/changeRequests/mine/withdraw"]
    assert sent[1][2]["expectedRevision"] == 2


def test_a_request_is_approved_where_openmetadata_offers_it_and_closed_elsewhere(scripts):
    sent = []

    class Api:
        def _call(self, method, path, body=None):
            sent.append((path, body))

    offered = {"id": "1", "availableTransitions": [{"id": "approve"}]}
    assert scripts.suggestions.answer(Api(), offered, "approve", "Built") == "Approved"
    assert scripts.suggestions.answer(Api(), {"id": "2"}, "approve", "Built & done") == "Cancelled"
    assert [path for path, _ in sent] == ["/v1/tasks/1/resolve", "/v1/tasks/2/close?comment=Built%20%26%20done"]
    assert sent[0][1]["resolutionType"] == "Approved"


def test_a_failed_withdrawal_is_not_a_failed_approval(scripts, monkeypatch, capsys):
    def refuse(api, about):
        raise urllib.error.HTTPError("x", 409, "Conflict", {}, None)

    done = []
    monkeypatch.setattr(scripts.suggestions, "publish", lambda *a: done.append("published"))
    monkeypatch.setattr(scripts.suggestions, "resolve", lambda *a: done.append("approved"))
    monkeypatch.setattr(scripts.suggestions, "withdraw_own", refuse)
    s = _suggestion(scripts, LAPS, [(None, "", "x")])._replace(form=True)
    scripts.suggestions.approve(None, None, {"about": {}}, s, "Merged")
    assert done == ["published", "approved"] and "is approved, but" in capsys.readouterr().out


class TasksServer:
    """One task, and everything sent about it."""

    def __init__(self, task):
        self.task, self.sent = task, []

    def __call__(self, host, token):
        return self

    def _call(self, method, path, body=None):
        if method == "GET":
            return self.task
        self.sent.append((path.split("?")[0], body))


@pytest.fixture
def run_suggestions(scripts, monkeypatch, tmp_path):
    def run(task, *argv):
        server = TasksServer(task)
        monkeypatch.setattr(scripts.suggestions, "OpenMetadataApi", server)
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        monkeypatch.setenv("OM_REVIEWER_JWT", "jwt")
        monkeypatch.setenv("DBT_TARGET", str(tmp_path / "never-parsed"))
        try:
            scripts.suggestions.main(list(argv))
        except SystemExit as e:
            return server.sent, str(e)
        return server.sent, None
    return run


def test_a_decision_posts_its_comment_and_needs_no_manifest(run_suggestions, tmp_path):
    text = tmp_path / "why.txt"
    text.write_text('Asked "how `hot`?" for $5', encoding="utf-8-sig")
    task = {"id": "1", "status": "Open", "type": "CustomTask", "category": "Custom", "assignees": [{"name": "wording_approvers"}],
            "availableTransitions": [{"id": "reject"}]}
    sent, error = run_suggestions(task, "reject", "TASK-1", "--file", str(text))
    assert error is None and [path for path, _ in sent] == ["/v1/tasks/1/resolve", "/v1/tasks/1/comments"]
    assert sent[1][1]["message"] == 'Asked "how `hot`?" for $5'


def test_nothing_is_done_to_a_task_assigned_to_someone_else(run_suggestions):
    form = {"id": "1", "status": "Open", "type": "DescriptionUpdate", "category": "MetadataUpdate",
            "about": {"type": "table", "id": "t", "fullyQualifiedName": LAPS}, "assignees": [{"name": "ann"}],
            "payload": {"fieldPath": "description", "newDescription": "Laps, in two lines."}}
    sent, error = run_suggestions(form, "approve", "TASK-1", "Merged")
    assert sent == [] and "isn't assigned" in error


def test_a_request_is_about_a_table_a_metric_or_gold(scripts):
    link = scripts.suggestions.about_link
    assert link(SUGGESTION_MANIFEST, "gold.fact_laps") == f"<#E::table::{LAPS}>"
    assert link(SUGGESTION_MANIFEST, None) == "<#E::databaseSchema::f1data_bigquery.p.gold>"
    assert link(SUGGESTION_MANIFEST, "pace") == "<#E::metric::pace>"
    for unknown in ("fact_laps", "gold.laps"):
        with pytest.raises(SystemExit):
            link(SUGGESTION_MANIFEST, unknown)

    sent = []

    class Api:
        def _call(self, method, path, body=None):
            sent.append(body)
            return {"taskId": "TASK-7"}

    assert scripts.suggestions.file_request(Api(), "New feed", "Asked by ann", link(SUGGESTION_MANIFEST, None)) == "TASK-7"
    assert sent[0]["about"].endswith(".gold>") and sent[0]["assignees"] == ["wording_approvers"]


def test_the_list_shows_what_to_judge(scripts):
    s = _suggestion(scripts, LAPS, [("a", "Older.", "New.")], ["tags of column a"])
    text = scripts.suggestions.report([s._replace(outdated=True, comments=[("ann", "Asked: x?")])], SUGGESTION_MANIFEST)
    for part in ("TASK-1", "dbt/models/gold/_gold.yml", "suggested: New.", "dbt has: Old.", "tags of column a", "outdated", "Asked: x?"):
        assert part in text


def test_refresh_keeps_the_reviewers_token_from_its_commands(scripts, monkeypatch):
    given = []
    monkeypatch.setenv("OM_REVIEWER_JWT", "from-environment")
    monkeypatch.setenv("OM_REQUESTER_JWT", "from-environment")
    monkeypatch.setattr(scripts.refresh, "tofu_outputs", dict)
    monkeypatch.setattr(scripts.refresh, "missing", lambda steps, conf: [])
    monkeypatch.setattr(scripts.refresh, "read_env_file", lambda text: {"OM_REVIEWER_JWT": "from-file"})
    monkeypatch.setattr(scripts.refresh, "_run", lambda command, env: given.append(env))
    scripts.refresh.main(["apis"])
    assert given and all(not {"OM_REVIEWER_JWT", "OM_REQUESTER_JWT"} & env.keys() and "OM_HOST_PORT" in env for env in given)
