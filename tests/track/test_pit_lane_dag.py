"""Which pit lanes track_pit_lane draws, and what it leaves where it can't: the DAG's tasks on a made-up lake."""
import importlib.util
import sys
from pathlib import Path

import pyarrow as pa
import pytest
from test_pit_lane import outline, race

from f1data.lake import partition_values
from f1data.track.alignment import layout_id

AIRFLOW = Path(__file__).parents[2] / "airflow"
MEETING, RACE = 1, 7
pytest.importorskip("airflow")


@pytest.fixture
def dag(monkeypatch):
    monkeypatch.syspath_prepend(str(AIRFLOW))
    spec = importlib.util.spec_from_file_location("track_pit_lane_dag", AIRFLOW / "dags/f1/track/pit_lane.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    location, visits = race()
    line = outline()
    line = line.append_column("method", pa.array(["m"] * line.num_rows))
    module.visits = {RACE: visits}
    module.lanes = {}
    module.sessions = [{"session_key": RACE, "meeting_key": MEETING, "year": 2026, "layout_id": "a", "visits": len(visits),
                        "session_name": "Race", "date_start": "2026-03-01"}]
    module.points = {MEETING: layout_id(line)}

    def files(table):
        if table.endswith("/outline"):
            return {f"{table}/year=2026/meeting_key={MEETING}/part-0.parquet": {"session_key": str(RACE), "layout_id": "a"}}
        return {name: metadata for name, (_, metadata) in module.lanes.items()}

    def write(table, name, *, metadata):
        module.lanes[name] = (table, metadata)
        return f"gs://bucket/{name}"

    monkeypatch.setattr(module, "layout_ids", lambda table: module.points)
    monkeypatch.setattr(module, "bronze_table", lambda *a, **k: None)
    monkeypatch.setattr(module, "_sessions", lambda: module.sessions)
    monkeypatch.setattr(module, "lake_files_metadata", files)
    monkeypatch.setattr(module, "read_lake_file", lambda name, columns=None: line if "/outline/" in name else location)
    monkeypatch.setattr(module, "_records", lambda endpoint, key: module.visits.get(key, []) if endpoint == "pit" else [])
    monkeypatch.setattr(module, "pit_visits", lambda records: records)
    monkeypatch.setattr(module, "write_and_upload", write)
    monkeypatch.setattr(module, "get_current_context", dict)
    yield module
    for loaded in [m for m in sys.modules if m == "include" or m.startswith("include.")]:
        del sys.modules[loaded]


def run(dag, **params):
    """The rows of each lane one run writes, by meeting."""
    params = {"meeting_keys": None, "max_builds": 10, "rebuild_all": False, **params}
    written = [dag.build.function(lane) for lane in dag.select_builds.function(params=params)]
    return {partition_values(uri.split("/", 3)[3])["meeting_key"]: dag.lanes[uri.split("/", 3)[3]][0].num_rows
            for uris in written for uri in uris}


def test_a_lane_is_drawn_once(dag):
    assert run(dag)[MEETING] > 500
    assert run(dag) == {}


def test_a_lane_beside_an_older_outline_goes_when_none_can_be_drawn(dag):
    run(dag)
    dag.points = {MEETING: "rebuilt"}
    dag.visits = {RACE: []}
    dag.layout_id = lambda table: "rebuilt"
    assert run(dag) == {MEETING: 0}
    assert run(dag) == {}


@pytest.mark.parametrize("sessions", ["none usable", "one that can't draw it"])
def test_no_lane_is_kept_as_such_until_there_is_another_session(dag, sessions):
    race_session = dag.sessions
    dag.visits[RACE], visits = [], dag.visits[RACE]
    if sessions == "none usable":
        dag.sessions = []
    assert run(dag) == {MEETING: 0}
    assert run(dag) == {}
    dag.sessions = [*race_session, {**race_session[0], "session_key": 8, "session_name": "Practice 1"}]
    dag.visits[8] = visits
    assert run(dag)[MEETING] > 500
