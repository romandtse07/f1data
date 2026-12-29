"""openmetadata/'s scripts, with OpenMetadata's HTTP API faked."""

import io
import json
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from f1data.lineage import BIGQUERY_NAMESPACE, external_table_dataset
from f1data.openmetadata import Catalog

OM_DIR = Path(__file__).parents[1] / "openmetadata"
HOST = "http://om:8585/api"


@pytest.fixture(scope="module")
def scripts():
    sys.path.insert(0, str(OM_DIR))
    try:
        import push_lineage
        import write_lake_manifest
    finally:
        sys.path.remove(str(OM_DIR))
    return SimpleNamespace(push=push_lineage, manifest=write_lake_manifest)


class FakeOpenMetadata:
    """urlopen for a server holding `entities` (FQN path -> id); records what it was sent."""

    def __init__(self, entities):
        self.entities = entities
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        path = request.full_url.removeprefix(HOST)
        if request.get_method() == "GET":
            if path not in self.entities:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
            body = {"id": self.entities[path]}
        else:
            body = {}
        return io.BytesIO(json.dumps(body).encode())

    def puts(self):
        return [(r.full_url, json.loads(r.data)) for r in self.requests if r.get_method() == "PUT"]


def lines(*events):
    return [json.dumps(e) + "\n" for e in events]


def complete(inputs, outputs, job="dag.task"):
    return {
        "eventType": "COMPLETE",
        "job": {"namespace": "f1data", "name": job},
        "inputs": [{"namespace": ns, "name": n} for ns, n in inputs],
        "outputs": [{"namespace": ns, "name": n} for ns, n in outputs],
    }


LAPS_CONTAINER = "/v1/containers/name/f1data_lake.bkt.openf1%2Flaps"
# What the renamed external tables report: <project>.bronze.<source>__<endpoint>.
BRONZE_LAPS = external_table_dataset("proj", "openf1/laps").name
LAPS_TABLE = f"/v1/tables/name/f1data_bigquery.{BRONZE_LAPS}"


def test_bronze_name_is_the_renamed_layout():
    assert BRONZE_LAPS == "proj.bronze.openf1__laps"


def test_push_resolves_ids_and_puts_lineage(scripts):
    om = FakeOpenMetadata({LAPS_CONTAINER: "c1", LAPS_TABLE: "t1"})
    api = scripts.push.OpenMetadataApi(HOST + "/", "tok", urlopen=om)
    events = lines(complete([("gs://bkt", "openf1/laps")], [(BIGQUERY_NAMESPACE, BRONZE_LAPS)]))
    counts = scripts.push.push(events, Catalog("bkt", "proj"), api, out=io.StringIO())

    assert counts == {"edges": 1, "sent": 1, "missing": 0, "skipped_datasets": 0}
    (url, body), = om.puts()
    assert url == HOST + "/v1/lineage"
    assert body["edge"]["fromEntity"] == {"id": "c1", "type": "container"}
    assert body["edge"]["toEntity"] == {"id": "t1", "type": "table"}
    assert all(r.get_header("Authorization") == "Bearer tok" for r in om.requests)


def test_push_skips_edges_to_entities_not_ingested_and_looks_each_up_once(scripts):
    om = FakeOpenMetadata({LAPS_CONTAINER: "c1"})
    api = scripts.push.OpenMetadataApi(HOST, "tok", urlopen=om)
    pair = ([("gs://bkt", "openf1/laps")], [(BIGQUERY_NAMESPACE, BRONZE_LAPS)])
    out = io.StringIO()
    counts = scripts.push.push(lines(complete(*pair, job="a"), complete(*pair, job="b")), Catalog("bkt", "proj"), api, out=out)

    assert counts["sent"] == 0 and counts["missing"] == 1
    assert om.puts() == []
    assert len(om.requests) == 2
    assert "missing in OpenMetadata" in out.getvalue()


def test_push_reports_unresolved_datasets(scripts):
    om = FakeOpenMetadata({})
    api = scripts.push.OpenMetadataApi(HOST, "tok", urlopen=om)
    out = io.StringIO()
    events = lines(complete([("gs://bkt", "fia/regulations")], [("gs://bkt", "fia/regulation_provisions")]))
    counts = scripts.push.push(events, Catalog("bkt", "proj"), api, out=out)
    assert counts == {"edges": 0, "sent": 0, "missing": 0, "skipped_datasets": 1}
    assert "skip (not ingested by OpenMetadata): gs://bkt fia/regulations" in out.getvalue()
    assert om.requests == []


def test_push_raises_on_errors_other_than_not_found(scripts):
    def failing(request):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    api = scripts.push.OpenMetadataApi(HOST, "tok", urlopen=failing)
    events = lines(complete([("gs://bkt", "openf1/laps")], [(BIGQUERY_NAMESPACE, BRONZE_LAPS)]))
    with pytest.raises(urllib.error.HTTPError):
        scripts.push.push(events, Catalog("bkt", "proj"), api, out=io.StringIO())


def test_dry_run_sends_nothing(scripts, tmp_path, monkeypatch, capsys):
    events = tmp_path / "events.jsonl"
    events.write_text("".join(lines(complete([("gs://bkt", "openf1/laps")], [(BIGQUERY_NAMESPACE, BRONZE_LAPS)]))))
    monkeypatch.setenv("LAKE_BUCKET", "bkt")
    monkeypatch.setenv("GCP_PROJECT", "proj")
    monkeypatch.delenv("OM_BOT_JWT", raising=False)
    assert scripts.push.main([str(events), "--dry-run"]) == 0
    assert f"f1data_lake.bkt.openf1/laps -> f1data_bigquery.{BRONZE_LAPS}" in capsys.readouterr().out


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
    assert [e["dataPath"] for e in entries] == ["openf1/laps"]
    assert "openf1/laps" not in empty and "openf1/drivers" in empty


def test_manifest_refuses_objects_from_another_bucket(scripts, tmp_path):
    with pytest.raises(ValueError, match="outside"):
        scripts.manifest.write_manifest(["gs://other/openf1/laps/year=2024/part-0.parquet"], "bkt", tmp_path / "m.json")


@pytest.mark.parametrize("workflow", sorted((OM_DIR / "workflows").glob("*.yaml")), ids=lambda p: p.name)
def test_workflow_templates_have_no_single_quotes(workflow):
    # metadata ingest fills ${VARS} with os.path.expandvars, which on Windows skips quoted text.
    assert "'" not in workflow.read_text(encoding="utf-8")
