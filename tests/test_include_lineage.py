"""airflow/include's lineage reports, with GCS and BigQuery faked and Airflow's real hook lineage collector."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId

pytest.importorskip("airflow.sdk.lineage")

AIRFLOW_DIR = Path(__file__).parents[1] / "airflow"
VARIABLES = {"raw_bucket": "bkt", "gcp_project": "proj", "bronze_location": "EU"}
LAKE = "gs://bkt"


def lake(table):
    return DatasetId(LAKE, table)


def bronze(source, table):
    return DatasetId(BIGQUERY_NAMESPACE, f"proj.bronze.{source}__{table}")


@pytest.fixture(scope="module")
def include():
    """The include modules, imported as the DAGs do (airflow/ on the path)."""
    sys.path.insert(0, str(AIRFLOW_DIR))
    try:
        from include import gcloud_bronze, gcloud_external_tables, gcloud_lake, lineage
    finally:
        sys.path.remove(str(AIRFLOW_DIR))
    return SimpleNamespace(
        lake=gcloud_lake, bronze=gcloud_bronze, external=gcloud_external_tables, lineage=lineage
    )


class FakeGCSHook:
    """A storage client that moves nothing; lists `blobs` for any prefix.

    upload and download fail the test: GCSHook's own report every object to the collector.
    """

    blobs: tuple[str, ...] = ()

    def upload(self, *args, **kwargs):
        raise AssertionError("GCSHook.upload reports per-object lineage")

    def download(self, *args, **kwargs):
        raise AssertionError("GCSHook.download reports per-object lineage")

    def get_conn(self):
        blob = SimpleNamespace(
            upload_from_filename=lambda filename, **kw: None,
            download_to_filename=lambda filename, **kw: pq.write_table(pa.table({"x": [1]}), filename),
            download_as_bytes=lambda **kw: b"%PDF",
        )
        return SimpleNamespace(
            bucket=lambda name: SimpleNamespace(blob=lambda name: blob),
            list_blobs=lambda bucket, **kw: [SimpleNamespace(name=n, metadata=None) for n in self.blobs],
        )


class FakeBigQuery:
    def query(self, sql, job_config=None):
        return SimpleNamespace(result=lambda: _Rows())

    def load_table_from_file(self, buffer, table_id, job_config=None, location=None):
        return SimpleNamespace(result=lambda: None, output_rows=1)


class _Rows(list):
    def to_arrow(self, **kw):
        return pa.table({"x": [1]})


@pytest.fixture
def collector(include, monkeypatch):
    from airflow.sdk.lineage import HookLineageCollector

    fresh = HookLineageCollector()
    monkeypatch.setattr(include.lineage, "get_hook_lineage_collector", lambda: fresh)
    variables = SimpleNamespace(get=lambda key, default=None: VARIABLES[key])
    for module in (include.lake, include.bronze, include.external):
        monkeypatch.setattr(module, "Variable", variables)
    for module in (include.lake, include.external):
        monkeypatch.setattr(module, "GCSHook", FakeGCSHook)
    monkeypatch.setattr(include.bronze, "_client", lambda: FakeBigQuery())
    monkeypatch.setattr(include.external, "BigQueryHook", lambda **kw: SimpleNamespace(insert_job=lambda **kw: None))
    monkeypatch.setattr(FakeGCSHook, "blobs", ())
    return fresh


@pytest.fixture
def to_openlineage(monkeypatch):
    """The Google provider's asset -> OpenLineage converters, as the OpenLineage provider calls them."""
    from airflow.providers.common.compat.openlineage import facet
    from airflow.providers.google.assets import bigquery, gcs

    monkeypatch.setattr(facet, "Dataset", DatasetId, raising=False)
    converters = {"gs": gcs.convert_asset_to_openlineage, "bigquery": bigquery.convert_asset_to_openlineage}

    def convert(infos):
        return {converters[i.asset.uri.split("://")[0]](i.asset, i.context) for i in infos}

    return convert


def test_asset_uri_round_trips_through_the_provider_converters(include, to_openlineage):
    from airflow.sdk import Asset

    for dataset in (lake("openf1/laps"), bronze("openf1", "laps")):
        info = SimpleNamespace(asset=Asset(uri=include.lineage.asset_uri(dataset)), context=None)
        assert to_openlineage([info]) == {dataset}


def test_reports_come_from_table_lineage_not_gcshook(include, collector):
    include.lake.read_lake_file("openf1/laps/year=2024/part-0.parquet")
    (info,) = collector.collected_assets.inputs
    assert f"{type(info.context).__module__}.{type(info.context).__name__}" == "include.lineage.TableLineage"


def test_track_crossings_mixed_lake_and_bronze(include, collector, to_openlineage):
    """What compute_crossings (dags/f1/track/crossings.py) calls, in its order."""
    lake_mod, bronze_mod = include.lake, include.bronze
    lake_mod.read_lake_file("openf1/location/year=2024/session_key=9000/part-0.parquet", ["x"])
    bronze_mod.bronze_table("track", "centerline", ["x"], meeting_key=1, method="m")
    bronze_mod.bronze_table("track", "segments", ["x"], meeting_key=1, method="m")
    bronze_mod.bronze_table("track", "alignment", ["x"], circuit_key=1, layout_id="l")
    lake_mod.read_lake_file("openf1/car_data/year=2024/session_key=9000/part-0.parquet", ["x"])
    table = pa.table({"x": [1]})
    lake_mod.write_and_upload(table, "track/crossings/year=2024/session_key=9000/part-0.parquet")
    lake_mod.write_and_upload(table, "track/alignment/year=2024/session_key=9000/part-0.parquet")

    collected = collector.collected_assets
    assert to_openlineage(collected.inputs) == {
        lake("openf1/location"),
        lake("openf1/car_data"),
        bronze("track", "centerline"),
        bronze("track", "segments"),
        bronze("track", "alignment"),
    }
    assert to_openlineage(collected.outputs) == {
        lake("track/crossings"),
        lake("track/alignment"),
    }


def test_many_files_of_one_table_are_one_dataset(include, collector):
    for key in range(5):
        include.lake.read_lake_file(f"openf1/location/year=2024/session_key={key}/part-0.parquet")
    (info,) = collector.collected_assets.inputs
    assert info.asset.uri == "gs://bkt/openf1/location"
    assert info.count == 5


def test_listings_are_reads(include, collector):
    include.lake.lake_files("openf1/location")
    include.lake.bucket_names("fia/regulations/")
    include.lake.bucket_metadata("fia/documents/")
    assert {i.asset.uri for i in collector.collected_assets.inputs} == {
        "gs://bkt/openf1/location", "gs://bkt/fia/regulations", "gs://bkt/fia/documents",
    }
    assert not collector.collected_assets.outputs


def test_non_lake_uploads_and_downloads_report_their_folder(include, collector, tmp_path):
    pdf = tmp_path / "fia/regulations/year=2024/sporting.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF")
    include.lake.upload(pdf, str(tmp_path))
    include.lake.download("fia/regulations/year=2024/sporting.pdf", tmp_path / "out.pdf")
    assert [i.asset.uri for i in collector.collected_assets.outputs] == ["gs://bkt/fia/regulations"]
    assert [i.asset.uri for i in collector.collected_assets.inputs] == ["gs://bkt/fia/regulations"]


def test_replace_bronze_table_is_an_output(include, collector):
    include.bronze.bronze_rows("multiviewer", "track_layout", ["x"])
    include.bronze.replace_bronze_table("track", "segments", pa.table({"x": [1]}))
    assert [i.asset.uri for i in collector.collected_assets.inputs] == ["bigquery://proj/bronze/multiviewer__track_layout"]
    assert [i.asset.uri for i in collector.collected_assets.outputs] == [
        "bigquery://proj/bronze/track__segments"
    ]


def test_external_table_reads_the_lake_table_and_writes_its_bronze_table(include, collector, monkeypatch):
    monkeypatch.setattr(FakeGCSHook, "blobs", ("openf1/laps/year=2024/meeting_key=1229/part-0.parquet",))
    assert include.external.create_external_table("openf1/laps")
    assert [i.asset.uri for i in collector.collected_assets.inputs] == ["gs://bkt/openf1/laps"]
    assert [i.asset.uri for i in collector.collected_assets.outputs] == ["bigquery://proj/bronze/openf1__laps"]


def test_skipped_external_table_writes_nothing(include, collector):
    assert not include.external.create_external_table("openf1/laps")
    assert not collector.collected_assets.outputs


def test_unnameable_dataset_is_skipped_not_raised(include, collector):
    include.lake.bucket_names("openf1/")
    assert not collector.collected_assets.inputs


class BrokenCollector:
    def add_output_asset(self, **kwargs):
        raise RuntimeError("collector broke")


def no_collector():
    raise RuntimeError("no collector")


@pytest.mark.parametrize("get_collector", [BrokenCollector, no_collector])
def test_a_failed_report_never_fails_the_task(include, collector, monkeypatch, caplog, get_collector):
    monkeypatch.setattr(include.lineage, "get_hook_lineage_collector", get_collector)
    uri = include.lake.write_and_upload(pa.table({"x": [1]}), "openf1/laps/year=2024/part-0.parquet")
    assert uri == "gs://bkt/openf1/laps/year=2024/part-0.parquet"
    assert "not reported" in caplog.text


def test_attended_file_transport(tmp_path, monkeypatch):
    """Runs where the OpenLineage client is installed (the Airflow image), skipped elsewhere."""
    pytest.importorskip("openlineage.client")
    sys.path.insert(0, str(AIRFLOW_DIR))
    try:
        from include.openlineage_transport import UNATTENDED, AttendedFileTransport
    finally:
        sys.path.remove(str(AIRFLOW_DIR))
    from openlineage.client.event_v2 import Job, Run, RunEvent, RunState
    from openlineage.client.transport.file import FileConfig

    event = RunEvent(eventType=RunState.COMPLETE, eventTime="2026-12-22T00:00:00Z",
                     run=Run(runId="01937b0c-0000-7000-8000-000000000000"), job=Job(namespace="f1data", name="j"))
    path = tmp_path / "events.jsonl"
    config = FileConfig(log_file_path=str(path), append=True)
    monkeypatch.delenv(UNATTENDED, raising=False)
    AttendedFileTransport(config).emit(event)
    assert len(path.read_text().splitlines()) == 1
    monkeypatch.setenv(UNATTENDED, "1")
    AttendedFileTransport(config).emit(event)
    assert len(path.read_text().splitlines()) == 1


class VariablesDownAfter:
    """Variables that answer until `down` is called (by a fake's write), then fail like an unreachable API server."""

    def __init__(self):
        self.is_down = False
        self.listing_is_the_step = False

    def listed(self):
        if self.listing_is_the_step:
            self.down()

    def down(self, *args, **kwargs):
        self.is_down = True

    def get(self, key, default=None):
        if self.is_down:
            raise ConnectionError("API server unreachable")
        return VARIABLES[key]


@pytest.fixture
def variables_down_after_write(include, collector, monkeypatch):
    variables = VariablesDownAfter()
    for module in (include.lake, include.bronze, include.external):
        monkeypatch.setattr(module, "Variable", variables)
    monkeypatch.setattr(include.bronze, "_client", lambda: SimpleNamespace(
        load_table_from_file=lambda *a, **kw: SimpleNamespace(result=variables.down, output_rows=1),
        query=lambda *a, **kw: SimpleNamespace(result=lambda: variables.down() or _Rows()),
    ))
    monkeypatch.setattr(include.external, "BigQueryHook", lambda **kw: SimpleNamespace(insert_job=variables.down))
    blob = SimpleNamespace(upload_from_filename=variables.down, download_to_filename=lambda filename, **kw: (
        pq.write_table(pa.table({"x": [1]}), filename), variables.down()))
    conn = SimpleNamespace(bucket=lambda name: SimpleNamespace(blob=lambda name: blob),
                           list_blobs=lambda bucket, **kw: variables.listed() or [
                               SimpleNamespace(name="openf1/laps/year=2024/part-0.parquet", metadata=None)])
    monkeypatch.setattr(FakeGCSHook, "get_conn", lambda self: conn)
    return collector


def test_variable_lookups_after_the_step_cant_fail_it(include, variables_down_after_write):
    """Every helper reads its Variables before the job, so a lookup failing once it's done can't fail the task."""
    collector = variables_down_after_write
    variables = include.bronze.Variable
    calls = [  # (call, whether a listing is its step: create_external_table's listing only precedes its job)
        (lambda: include.bronze.replace_bronze_table("track", "segments", pa.table({"x": [1]})), False),
        (lambda: include.bronze.bronze_rows("multiviewer", "track_layout", ["x"]), False),
        (lambda: include.bronze.bronze_table("multiviewer", "track_layout", ["x"], meeting_key=1), False),
        (lambda: include.external.create_external_table("openf1/laps"), False),
        (lambda: include.lake.write_and_upload(pa.table({"x": [1]}), "openf1/laps/year=2024/part-0.parquet"), False),
        (lambda: include.lake.read_lake_file("openf1/laps/year=2024/part-0.parquet"), False),
        (lambda: include.lake.lake_files("openf1/laps"), True),
        (lambda: include.lake.bucket_names("fia/regulations/"), True),
    ]
    for call, listing_is_the_step in calls:
        variables.is_down, variables.listing_is_the_step = False, listing_is_the_step
        call()
        assert variables.is_down
    assert {i.asset.uri for i in collector.collected_assets.outputs} == {
        "bigquery://proj/bronze/track__segments", "bigquery://proj/bronze/openf1__laps", "gs://bkt/openf1/laps",
    }


def test_read_object_returns_bytes_and_reports_the_folder(include, collector):
    """What fia_decisions' read_decision reads a PDF with; FakeGCSHook.download would fail the test."""
    assert include.lake.read_object("fia/documents/year=2024/event=bahrain_grand_prix/doc.pdf") == b"%PDF"
    assert [i.asset.uri for i in collector.collected_assets.inputs] == ["gs://bkt/fia/documents"]
    assert not collector.collected_assets.outputs


@pytest.fixture
def located(monkeypatch, include):
    """The bucket and project in the environment, as the DAGs see them when parsed."""
    monkeypatch.setenv(include.lineage.BUCKET_ENV, "bkt")
    monkeypatch.setenv(include.lineage.PROJECT_ENV, "proj")
    return include.lineage


def test_declare_turns_flows_into_xlets_after_the_assets(located):
    from airflow.sdk import Asset

    asset = Asset(name="openf1_lake_facts")
    got = located.declare(
        located.flow("laps", [located.Api("openf1", "laps")], [located.Lake("openf1/laps")]),
        checks=[located.Bronze("openf1", "sessions")],
        inlets=[asset],
    )
    assert got["inlets"] == [
        asset,
        {"entity": "apiEndpoint", "fqn": "openf1_api.endpoints.laps", "key": "laps"},
        {"entity": "table", "fqn": "f1data_bigquery.proj.bronze.openf1__sessions", "key": located.CHECKS_KEY},
    ]
    assert got["outlets"] == [{"entity": "container", "fqn": "f1data_lake.bkt.openf1/laps", "key": "laps"}]


def test_declare_without_the_environment_keeps_only_the_assets(include, monkeypatch):
    monkeypatch.delenv(include.lineage.BUCKET_ENV, raising=False)
    got = include.lineage.declare(include.lineage.flow("k", [include.lineage.Lake("openf1/laps")]), outlets=["a"])
    assert got == {"inlets": [], "outlets": ["a"]}


@pytest.mark.parametrize("dataset", [("Api", ("openf1", "not_an_endpoint")), ("Lake", ("openf1/not_a_table",))])
def test_declare_skips_what_openmetadata_doesnt_have_with_a_warning(located, dataset, caplog):
    kind, args = dataset
    kept = located.Lake("openf1/laps")
    with caplog.at_level("WARNING", logger=located.log.name):
        got = located.declare(located.flow("k", [getattr(located, kind)(*args), kept]))
    assert [x["fqn"] for x in got["inlets"]] == ["f1data_lake.bkt.openf1/laps"]
    assert len(caplog.messages) == 1 and "not declared" in caplog.messages[0]


def test_a_report_the_task_didnt_declare_is_a_warning(located, collector, monkeypatch, caplog):
    import airflow.sdk

    declared = located.declare(located.flow("k", [located.Lake("openf1/laps")]))
    task = SimpleNamespace(task_id="build", **declared)
    monkeypatch.setattr(airflow.sdk, "get_current_context", lambda: {"task": task})
    with caplog.at_level("WARNING", logger=located.log.name):
        located.report_input(located.lake_dataset, "bkt", "openf1/laps/year=2024/part-0.parquet")
        assert caplog.messages == []
        located.report_input(located.lake_dataset, "bkt", "openf1/location/year=2024/part-0.parquet")
    assert caplog.messages == ["lineage: build read f1data_lake.bkt.openf1/location, which its declare() inlets don't list"]


def test_writing_what_the_task_declared_only_as_a_check_is_a_warning(located, collector, monkeypatch, caplog):
    import airflow.sdk

    # A check draws no edge, so writing there would lose one.
    declared = located.declare(checks=[located.Lake("openf1/laps")])
    task = SimpleNamespace(task_id="build", **declared)
    monkeypatch.setattr(airflow.sdk, "get_current_context", lambda: {"task": task})
    with caplog.at_level("WARNING", logger=located.log.name):
        located.report_input(located.lake_dataset, "bkt", "openf1/laps/year=2024/part-0.parquet")
        assert caplog.messages == []
        located.report_output(located.lake_dataset, "bkt", "openf1/laps/year=2024/part-0.parquet")
    assert caplog.messages == ["lineage: build wrote f1data_lake.bkt.openf1/laps, which its declare() outlets don't list"]
