"""airflow/include's lineage: what tasks declare, and what the helpers report, with GCS and BigQuery faked."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId

pytest.importorskip("airflow.sdk")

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
    """A storage client that moves nothing; lists `blobs` for any prefix."""

    blobs: tuple[str, ...] = ()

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
def reported(include, monkeypatch):
    """The datasets the helpers report, as they reach the check against the declarations."""
    found = SimpleNamespace(inputs=set(), outputs=set())
    monkeypatch.setattr(include.lineage, "_check_declared",
                        lambda dataset, is_input: (found.inputs if is_input else found.outputs).add(dataset))
    variables = SimpleNamespace(get=lambda key, default=None: VARIABLES[key])
    for module in (include.lake, include.bronze, include.external):
        monkeypatch.setattr(module, "Variable", variables)
    for module in (include.lake, include.external):
        monkeypatch.setattr(module, "GCSHook", FakeGCSHook)
    monkeypatch.setattr(include.bronze, "_client", lambda: FakeBigQuery())
    monkeypatch.setattr(include.external, "BigQueryHook", lambda **kw: SimpleNamespace(insert_job=lambda **kw: None))
    monkeypatch.setattr(FakeGCSHook, "blobs", ())
    return found


def test_track_crossings_mixed_lake_and_bronze(include, reported):
    """What compute_crossings (dags/f1/track/crossings.py) calls, in its order."""
    lake_mod, bronze_mod = include.lake, include.bronze
    bronze_mod.bronze_table("track", "centerline", ["x"], meeting_key=1, method="m")
    bronze_mod.bronze_table("track", "segments", ["x"], meeting_key=1, method="m")
    lake_mod.read_lake_file("openf1/location/year=2024/session_key=9000/part-0.parquet", ["x"])
    bronze_mod.bronze_table("track", "alignment", ["x"], circuit_key=1, layout_id="l")
    table = pa.table({"x": [1]})
    lake_mod.write_and_upload(table, "track/placements/year=2024/session_key=9000/part-0.parquet")
    lake_mod.read_lake_file("openf1/car_data/year=2024/session_key=9000/part-0.parquet", ["x"])
    lake_mod.write_and_upload(table, "track/crossings/year=2024/session_key=9000/part-0.parquet")
    lake_mod.write_and_upload(table, "track/alignment/year=2024/session_key=9000/part-0.parquet")

    assert reported.inputs == {
        lake("openf1/location"),
        lake("openf1/car_data"),
        bronze("track", "centerline"),
        bronze("track", "segments"),
        bronze("track", "alignment"),
    }
    assert reported.outputs == {
        lake("track/placements"),
        lake("track/crossings"),
        lake("track/alignment"),
    }


def test_listings_are_reads(include, reported):
    include.lake.lake_files("openf1/location")
    include.lake.bucket_names("fia/regulations/")
    include.lake.bucket_metadata("fia/documents/")
    assert reported.inputs == {
        lake("openf1/location"), lake("fia/regulations"), lake("fia/documents"),
    }
    assert not reported.outputs


def test_non_lake_uploads_and_downloads_report_their_folder(include, reported, tmp_path):
    pdf = tmp_path / "fia/regulations/year=2024/sporting.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF")
    include.lake.upload(pdf, str(tmp_path))
    include.lake.download("fia/regulations/year=2024/sporting.pdf", tmp_path / "out.pdf")
    assert reported.outputs == {lake("fia/regulations")}
    assert reported.inputs == {lake("fia/regulations")}


def test_replace_bronze_table_is_an_output(include, reported):
    include.bronze.bronze_rows("multiviewer", "track_layout", ["x"])
    include.bronze.replace_bronze_table("track", "segments", pa.table({"x": [1]}))
    assert reported.inputs == {bronze("multiviewer", "track_layout")}
    assert reported.outputs == {bronze("track", "segments")}


def test_external_table_reads_the_lake_table_and_writes_its_bronze_table(include, reported, monkeypatch):
    monkeypatch.setattr(FakeGCSHook, "blobs", ("openf1/laps/year=2024/meeting_key=1229/part-0.parquet",))
    assert include.external.create_external_table("openf1/laps")
    assert reported.inputs == {lake("openf1/laps")}
    assert reported.outputs == {bronze("openf1", "laps")}


def test_skipped_external_table_writes_nothing(include, reported):
    assert not include.external.create_external_table("openf1/laps")
    assert not reported.outputs


def test_unnameable_dataset_is_skipped_not_raised(include, reported):
    include.lake.bucket_names("openf1/")
    assert not reported.inputs


def test_a_failed_check_never_fails_the_task(include, reported, monkeypatch, caplog):
    def broken(*args):
        raise RuntimeError("check broke")

    monkeypatch.setattr(include.lineage, "_check_declared", broken)
    uri = include.lake.write_and_upload(pa.table({"x": [1]}), "openf1/laps/year=2024/part-0.parquet")
    assert uri == "gs://bkt/openf1/laps/year=2024/part-0.parquet"
    assert "not checked" in caplog.text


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
def variables_down_after_write(include, reported, monkeypatch):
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
    return reported


def test_variable_lookups_after_the_step_cant_fail_it(include, variables_down_after_write):
    """Every helper reads its Variables before the job, so a lookup failing once it's done can't fail the task."""
    reported = variables_down_after_write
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
    assert reported.outputs == {
        bronze("track", "segments"), bronze("openf1", "laps"), lake("openf1/laps"),
    }


def test_read_object_returns_bytes_and_reports_the_folder(include, reported):
    """What fia_decisions' read_decision reads a PDF with; FakeGCSHook.download would fail the test."""
    assert include.lake.read_object("fia/documents/year=2024/event=bahrain_grand_prix/doc.pdf") == b"%PDF"
    assert reported.inputs == {lake("fia/documents")}
    assert not reported.outputs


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


def test_a_report_the_task_didnt_declare_is_a_warning(located, monkeypatch, caplog):
    import airflow.sdk

    declared = located.declare(located.flow("k", [located.Lake("openf1/laps")]))
    task = SimpleNamespace(task_id="build", **declared)
    monkeypatch.setattr(airflow.sdk, "get_current_context", lambda: {"task": task})
    with caplog.at_level("WARNING", logger=located.log.name):
        located.report_input(located.lake_dataset, "bkt", "openf1/laps/year=2024/part-0.parquet")
        assert caplog.messages == []
        located.report_input(located.lake_dataset, "bkt", "openf1/location/year=2024/part-0.parquet")
    assert caplog.messages == ["lineage: build read f1data_lake.bkt.openf1/location, which its declare() inlets don't list"]


def test_writing_what_the_task_declared_only_as_a_check_is_a_warning(located, monkeypatch, caplog):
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
