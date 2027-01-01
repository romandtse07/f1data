"""Which sessions track_crossings computes, and how much of each: the DAG's tasks on a made-up lake."""
import importlib.util
import sys
from pathlib import Path

import pyarrow as pa
import pytest
from test_track_crossings import drive, stadium_row

from f1data.lake import partition_values
from f1data.track.alignment import layout_id
from f1data.track.segments import centerline_table, segments_table

AIRFLOW = Path(__file__).parents[2] / "airflow"
SESSION, MEETING = 9472, 1229
pytest.importorskip("airflow")


def name(table, session=SESSION):
    return f"{table}/year=2024/session_key={session}/part-0.parquet"


class Lake:
    """The lake and bronze, as the DAG's helpers see them: tables and metadata by file name."""

    def __init__(self, method):
        row = stadium_row()
        self.line, self.segments = (
            t.set_column(t.schema.get_field_index("method"), "method", pa.array([method] * t.num_rows))
            for t in (centerline_table(row), segments_table(row)))
        location, car_data = drive(self.line, [1, 44])
        self.files = {name("openf1/location"): (location, {}), name("openf1/car_data"): (car_data, {})}
        self.written, self.read = [], []

    def lake_files(self, table):
        return [n for n in self.files if n.startswith(f"{table}/")]

    def lake_files_metadata(self, table):
        return {n: self.files[n][1] for n in self.lake_files(table)}

    def read_lake_file(self, file, columns=None):
        self.read.append(file)
        return self.files[file][0].select(columns) if columns else self.files[file][0]

    def write_and_upload(self, table, file, *, metadata=None):
        self.files[file] = (table, metadata or {})
        self.written.append(file.split("/")[1])
        return f"gs://bucket/{file}"

    def bronze_table(self, source, endpoint, columns, **where):
        return {"centerline": self.line, "segments": self.segments}[endpoint].select(columns)

    def bronze_rows(self, source, endpoint, columns, **where):
        if endpoint == "sessions":
            return [{"session_key": SESSION, "meeting_key": MEETING}]
        return self.bronze_table(source, endpoint, columns).to_pylist()

    def set_segments(self, column, change):
        i = self.segments.schema.get_field_index(column)
        values = pa.array([change(v) for v in self.segments[column].to_pylist()], self.segments.schema.field(i).type)
        self.segments = self.segments.set_column(i, self.segments.schema.field(i), values)


@pytest.fixture
def dag(monkeypatch):
    monkeypatch.syspath_prepend(str(AIRFLOW))
    spec = importlib.util.spec_from_file_location("track_crossings_dag", AIRFLOW / "dags/f1/track/crossings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.lake = Lake(module.METHOD)
    for helper in ("read_lake_file", "write_and_upload", "bronze_table", "bronze_rows", "lake_files_metadata"):
        monkeypatch.setattr(module, helper, getattr(module.lake, helper))
    monkeypatch.setattr(module, "_session_files", lambda endpoint: {
        partition_values(n)["session_key"]: partition_values(n)["year"] for n in module.lake.lake_files(f"openf1/{endpoint}")})
    monkeypatch.setattr(module, "_prior_alignments", lambda circuit_key, layout: [])
    monkeypatch.setattr(module, "get_current_context", dict)
    yield module
    for loaded in [m for m in sys.modules if m == "include" or m.startswith("include.")]:
        del sys.modules[loaded]


def run(dag, **params):
    """What one run writes, in order."""
    dag.lake.written, dag.lake.read = [], []
    params = {"session_keys": [], "meeting_keys": [], "max_sessions": 10, "recompute_all": False, **params}
    for session in dag.select_sessions.function(params=params):
        dag.compute_crossings.function(session)
    return dag.lake.written


EVERYTHING = ["placements", "crossings", "alignment"]


def test_a_session_is_computed_once(dag):
    assert run(dag) == EVERYTHING
    assert dag.lake.files[name("track/crossings")][0].num_rows > 0
    assert run(dag) == []


def test_new_names_make_nothing_due(dag):
    run(dag)
    dag.lake.set_segments("label", lambda label: f"{label}x")
    assert run(dag) == []


def test_moved_boundaries_are_timed_from_the_placements(dag):
    run(dag)
    dag.lake.set_segments("start_m", lambda m: m + 7 if m else m)
    assert run(dag) == ["crossings"]
    assert name("openf1/location") not in dag.lake.read
    timed = dag.lake.files[name("track/crossings")][0]
    assert set(timed["at_m"].to_pylist()) == set(dag.lake.segments["start_m"].to_pylist())
    assert run(dag) == []
    # The same as from scratch.
    assert run(dag, session_keys=[SESSION]) == EVERYTHING
    assert dag.lake.files[name("track/crossings")][0].equals(timed)


def test_another_centerline_or_placing_means_placing_again(dag, monkeypatch):
    run(dag)
    x = dag.lake.line.schema.get_field_index("x_m")
    dag.lake.line = dag.lake.line.set_column(x, "x_m", pa.array([v + 0.01 for v in dag.lake.line["x_m"].to_pylist()]))
    assert run(dag) == EVERYTHING
    assert dag.lake.files[name("track/placements")][1]["layout_id"] == layout_id(dag.lake.line)
    assert run(dag) == []
    monkeypatch.setattr(dag, "PLACING", "another")
    assert run(dag) == EVERYTHING


@pytest.mark.parametrize("lost", ["placements", "crossings", "alignment"])
def test_a_missing_file_is_made_again(dag, lost):
    run(dag)
    del dag.lake.files[name(f"track/{lost}")]
    assert run(dag) == (["crossings"] if lost == "crossings" else EVERYTHING)
    assert run(dag) == []


def test_sessions_from_before_placements_are_due(dag):
    run(dag)
    del dag.lake.files[name("track/placements")]
    crossings, metadata = dag.lake.files[name("track/crossings")]
    dag.lake.files[name("track/crossings")] = (crossings, {k: metadata[k] for k in ("method", "layout_id", "alignment")})
    assert run(dag) == EVERYTHING


def test_recompute_all_places_again(dag):
    run(dag)
    assert run(dag, recompute_all=True) == EVERYTHING


def test_a_run_that_failed_halfway_is_done_again(dag, monkeypatch):
    """Placed again on the same layout, but with another alignment, and the alignment's upload failed."""
    run(dag)
    placed, metadata = dag.lake.files[name("track/placements")]
    dag.lake.files[name("track/placements")] = (placed, {**metadata, "alignment": "0.500,0.000,0.000000"})
    assert run(dag) == EVERYTHING
    assert dag.lake.files[name("track/alignment")][1] == dag.lake.files[name("track/placements")][1]


def test_a_line_replaced_since_the_sessions_were_selected_is_placed_on(dag):
    run(dag)
    dag.lake.set_segments("start_m", lambda m: m + 7 if m else m)
    params = {"session_keys": [], "meeting_keys": [], "max_sessions": 10, "recompute_all": False}
    (session,) = dag.select_sessions.function(params=params)
    x = dag.lake.line.schema.get_field_index("x_m")
    dag.lake.line = dag.lake.line.set_column(x, "x_m", pa.array([v + 0.01 for v in dag.lake.line["x_m"].to_pylist()]))
    dag.lake.written = []
    dag.compute_crossings.function(session)
    assert dag.lake.written == EVERYTHING


def test_no_more_than_max_sessions_but_the_named_ones(dag):
    assert run(dag, max_sessions=0) == []
    assert run(dag, max_sessions=0, session_keys=[SESSION]) == EVERYTHING
