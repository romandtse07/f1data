"""
## Track pit lane

Draws the pit lane beside each track outline (track_outline) from a session's pit visits
(f1data.track.pit_lane): OpenF1 positions between leaving the outline and rejoining it, around the
times of OpenF1's pit records, or of the out-laps in races and sprints it has none for (before Spain 2023). Writes track/pit_lane/year=YYYY/meeting_key=N/part-0.parquet
(bronze.track__pit_lane in BigQuery), named after the outline's file, with what it was drawn with
as metadata: `method`, `outline_points` (a fingerprint of the outline's points), `session_key` and
`tried_session_keys`.

A lane is due when there is no file for its outline, or its file was drawn with another method, beside
an outline with other points (track_outline rebuilt it), or without trying a session that now comes
before the one it used. An outline rebuilt with the same points, or any other run upstream, makes
nothing due. New pit records or positions of a session already used don't either: name its
meeting in `meeting_keys`.

Drawn from the outline's own session, else its weekend's race, then the weekend's other sessions, then
the season's others on that layout (pit_lane.lane_sessions). When none can draw it the build is skipped
(and tried again next run) and the outline has no pit lane: another season's is never used.
At most `max_builds` due lanes per run, newest first. Forced builds don't count toward it:
- `meeting_keys`: the lanes beside these meetings' outlines, even if up to date
- `rebuild_all`: every lane

Runs after any track_outline run that wrote outlines and any f1_dim_extract or f1_fact_extract run that
wrote files (pit records, positions), and by hand. Publishes track_lake_pit_lane when it writes files,
so the BigQuery external table gets made.
"""

import json
from collections import Counter

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException
from include.lineage import Bronze, Lake, declare, flow
from include.gcloud_bronze import bronze_column, bronze_rows, bronze_table
from include.gcloud_lake import (
    lake_files,
    lake_files_metadata,
    read_lake_file,
    write_and_upload,
)
from include.lake_assets import (
    OPENF1_LAKE_DIMS,
    OPENF1_LAKE_FACTS,
    TRACK_LAKE_OUTLINE,
    TRACK_LAKE_PIT_LANE,
    publish_lake_update,
)

from f1data import track
from f1data.lake import lake_name, lake_table, partition_values
from f1data.openf1 import SOURCE as OPENF1
from f1data.openf1.extract import PAYLOAD_COLUMN, dim_records
from f1data.track.alignment import layout_id, layout_ids
from f1data.track.outline import METHOD as OUTLINE_METHOD
from f1data.track.outline import OUTLINE_ENDPOINT
from f1data.track.pit_lane import (
    METHOD,
    MIN_VISITS,
    PIT_LANE_ENDPOINT,
    build_pit_lane,
    lane_is_current,
    lane_metadata,
    lane_sessions,
    out_lap_visits,
    pit_visits,
)
from f1data.track.segments import CENTERLINE_ENDPOINT
from f1data.track.segments import METHOD as LAYOUT_METHOD

_RACE = "Race"
_LOCATION_COLUMNS = ["date", "driver_number", "x", "y"]
_POINT_COLUMNS = ["meeting_key", "point", "x_m", "y_m", "method"]


def _records(endpoint: str, session_key: int) -> list[dict]:
    return dim_records(bronze_table(OPENF1, endpoint, [PAYLOAD_COLUMN], session_key=session_key)[PAYLOAD_COLUMN].to_pylist())


def _sessions() -> list[dict]:
    """Every session with positions, as pit_lane.lane_sessions takes them."""
    location = {partition_values(n).get("session_key") for n in lake_files(lake_table(OPENF1, "location"))}
    visits = Counter(bronze_column(OPENF1, "pit", "session_key"))
    layout_of = layout_ids(bronze_table(track.SOURCE, CENTERLINE_ENDPOINT, _POINT_COLUMNS, method=LAYOUT_METHOD))
    found = []
    for r in bronze_rows(OPENF1, "sessions", ["session_key", "meeting_key", "year", "payload"]):
        if r["session_key"] not in location:
            continue
        payload = json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"]
        count = visits[r["session_key"]]
        if count < MIN_VISITS and payload.get("session_type") == _RACE:  # sprints too
            count = len(out_lap_visits(_records("laps", r["session_key"])))
        found.append({"session_key": r["session_key"], "meeting_key": r["meeting_key"], "year": r["year"],
                      "layout_id": layout_of.get(r["meeting_key"]), "visits": count,
                      "session_name": payload.get("session_name"), "date_start": payload.get("date_start") or ""})
    return found


@task(**declare(checks=[
    Lake(lake_table(OPENF1, "location")), Bronze(OPENF1, "sessions"), Bronze(OPENF1, "pit"), Bronze(OPENF1, "laps"),
    Bronze(track.SOURCE, CENTERLINE_ENDPOINT), Lake(lake_table(track.SOURCE, OUTLINE_ENDPOINT)),
    Bronze(track.SOURCE, OUTLINE_ENDPOINT), Lake(lake_table(track.SOURCE, PIT_LANE_ENDPOINT)),
]))
def select_builds(params=None):
    points = layout_ids(bronze_table(track.SOURCE, OUTLINE_ENDPOINT, _POINT_COLUMNS, method=OUTLINE_METHOD))
    existing = {partition_values(n)["meeting_key"]: m
                for n, m in lake_files_metadata(lake_table(track.SOURCE, PIT_LANE_ENDPOINT)).items()}
    sessions = _sessions()
    builds = []
    for name, metadata in lake_files_metadata(lake_table(track.SOURCE, OUTLINE_ENDPOINT)).items():
        keys = partition_values(name)
        if keys["meeting_key"] not in points:
            continue  # another method's, or written since the points were read
        outline = {**keys, "session_key": int(metadata["session_key"]), "layout_id": metadata["layout_id"]}
        builds.append({**keys, "session_keys": lane_sessions(outline, sessions)})
    forced = {int(m) for m in params["meeting_keys"] or []}
    unknown = forced - {b["meeting_key"] for b in builds}
    if unknown:
        raise AirflowFailException(f"meeting_keys with no outline to draw a pit lane beside: {sorted(unknown)}")
    for b in builds:
        if not b["session_keys"]:
            print(f"{b['year']} meeting {b['meeting_key']}: NO PIT LANE, no session of its season and layout has "
                  "positions and enough pit visits")
    drawable = [b for b in builds if b["session_keys"]]
    done = {b["meeting_key"] for b in drawable
            if lane_is_current(existing.get(b["meeting_key"]), points[b["meeting_key"]], b["session_keys"])}
    if params["rebuild_all"]:
        todo = drawable
    else:
        due = sorted((b for b in drawable if b["meeting_key"] not in forced | done),
                     key=lambda b: (b["year"], b["meeting_key"]), reverse=True)
        todo = [b for b in drawable if b["meeting_key"] in forced] + due[:params["max_builds"]]
    print(f"{len(builds)} outlines, {len(drawable)} with sessions to draw a pit lane from, {len(done)} up to date with "
          f"{METHOD}, {len(todo)} to build" + (" (rebuild_all)" if params["rebuild_all"] else ""))
    return todo


# CPU-bound in the worker, like track_outline: a few at a time.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=2, **declare(
    flow(PIT_LANE_ENDPOINT,
         [Lake(lake_table(OPENF1, "location")), Bronze(OPENF1, "pit"), Bronze(OPENF1, "laps"),
          Lake(lake_table(track.SOURCE, OUTLINE_ENDPOINT))],
         [Lake(lake_table(track.SOURCE, PIT_LANE_ENDPOINT))]),
    inlets=[OPENF1_LAKE_DIMS, OPENF1_LAKE_FACTS, TRACK_LAKE_OUTLINE],
))
def build(lane):
    """Draws from the first of its sessions that can."""
    meeting, year = lane["meeting_key"], lane["year"]
    get_current_context()["label"] = f"{year} meeting {meeting}"
    outline = read_lake_file(lake_name(track.SOURCE, OUTLINE_ENDPOINT, year, meeting_key=meeting))
    tried = []
    for key in lane["session_keys"]:
        tried.append(key)
        location = read_lake_file(lake_name(OPENF1, "location", year, session_key=key), _LOCATION_COLUMNS)
        # As _sessions counted them.
        visits = pit_visits(_records("pit", key))
        if len(visits) < MIN_VISITS:
            visits = out_lap_visits(_records("laps", key))
        try:
            table = build_pit_lane(location, outline, visits, session_key=key)
        except ValueError as e:
            print(f"no pit lane from {e}")
            continue
        row = table.slice(0, 1).to_pylist()[0]
        print(f"session {key}: {row['lane_length_m']:.0f} m from {row['visits']} of {len(visits)} visits, "
              f"leaves the outline at {row['entry_m']:.0f} m, rejoins at {row['exit_m']:.0f} m")
        name = lake_name(track.SOURCE, PIT_LANE_ENDPOINT, year, meeting_key=meeting)
        # The outline read here, not the one selected: it may have been rebuilt in between.
        return [write_and_upload(table, name, metadata=lane_metadata(layout_id(outline), tried))]
    raise AirflowSkipException(f"{year} meeting {meeting}: NO PIT LANE from any of sessions {tried}")


# all_done: publish what did upload even if some builds failed.
@task(outlets=[TRACK_LAKE_PIT_LANE], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(TRACK_LAKE_PIT_LANE, uploads, outlet_events)


@task
def all_built(uploads):
    """Upstream-fails when any build did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="track_pit_lane",
    schedule=TRACK_LAKE_OUTLINE | OPENF1_LAKE_DIMS | OPENF1_LAKE_FACTS,
    default_args={"retries": 2},
    tags=["f1", "track"],
    max_active_runs=1,
    params={
        "meeting_keys": Param(None, type=["array", "null"],
                              description="Draw the pit lanes beside these meetings' outlines, even if up to date (on top of max_builds)"),
        "max_builds": Param(100, type="integer", minimum=0, description="Most due pit lanes to draw this run, newest first, besides meeting_keys (0 = only those)"),
        "rebuild_all": Param(False, type="boolean", description="Draw every pit lane again, not only meeting_keys, ignoring max_builds"),
    },
)
def track_pit_lane():
    uploads = build.expand(lane=select_builds())
    publish_lake_update_task(uploads)
    all_built(uploads)


track_pit_lane()
