"""
## Track outline

Builds a centerline from a session's own OpenF1 positions (f1data.track.outline), for
layouts where MultiViewer's outline differs from the path the feed is snapped to. One per circuit,
MultiViewer layout and season, from that season's first race on the layout, or a fallback (below). Writes
track/outline/year=YYYY/meeting_key=N/part-0.parquet (the race's meeting), with the
file's `method`, `layout_id` (of the MultiViewer centerline it was built on), `circuit_key` and
`session_key` as metadata. track_segments turns the outlines into every meeting's
`outline.METHOD` centerline and segments.

A build is due when there is no file for it, or its file was built with another method, on
another layout (MultiViewer redrew it), or from a session it wouldn't be built from now.
Positions are placed on MultiViewer's centerline in its frame first (track_alignment, fitted afresh
for the session). A race whose positions leave part of the lap uncovered, or don't follow it, gives way to
its weekend's other sessions, latest first, then the season's next race on the layout; when none can be
built the build is skipped (and tried again next run), and the
layout keeps the nearest season's outline, or MultiViewer's.
At most `max_builds` due builds per run, newest first. Forced builds don't count toward it:
- `meeting_keys`: builds whose race is in these meetings, even if done
- `rebuild_all`: every build

Runs after any f1_fact_extract run that wrote files (a race's positions) and any
track_segments run (a redrawn layout), and by hand. Publishes
track_lake_outline when it writes files, for track_segments.
"""

import json

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException
from include.lineage import Bronze, Lake, declare, flow
from include.gcloud_bronze import bronze_rows, bronze_table
from include.gcloud_lake import (
    lake_files,
    lake_files_metadata,
    read_lake_file,
    write_and_upload,
)
from include.lake_assets import (
    OPENF1_LAKE_FACTS,
    TRACK_LAKE_OUTLINE,
    TRACK_SEGMENTS,
    publish_lake_update,
)

from f1data import track
from f1data.lake import lake_name, lake_table, partition_values
from f1data.openf1 import SOURCE as OPENF1
from f1data.track.alignment import layout_ids, session_alignment
from f1data.track.outline import (
    METHOD,
    OUTLINE_ENDPOINT,
    build_outline,
    build_sessions,
)
from f1data.track.segments import CENTERLINE_ENDPOINT, SEGMENTS_ENDPOINT
from f1data.track.segments import METHOD as LAYOUT_METHOD

_LOCATION_COLUMNS = ["date", "driver_number", "x", "y"]
_CENTERLINE_COLUMNS = ["meeting_key", "point", "x_m", "y_m", "s_m", "heading_rad", "lap_length_m", "method"]
_SEGMENTS_COLUMNS = ["segment", "start_m", "circuit_key", "layout_year", "method"]
_RACE = "Race"


def _metadata_of(build: dict, session_key: int) -> dict[str, str]:
    return {"method": METHOD, "layout_id": build["layout_id"], "circuit_key": str(build["circuit_key"]),
            "session_key": str(session_key)}


def _sessions_of(build: dict) -> list[int]:
    """The sessions an outline may be built from, in order: the season's first race on the layout, then its fallbacks."""
    return [build["session_key"], *build["fallback_session_keys"]]


@task(**declare(checks=[
    Lake(lake_table(OPENF1, "location")), Bronze(OPENF1, "sessions"), Bronze(track.SOURCE, SEGMENTS_ENDPOINT),
    Bronze(track.SOURCE, CENTERLINE_ENDPOINT), Lake(lake_table(track.SOURCE, OUTLINE_ENDPOINT)),
]))
def select_builds(params=None):
    location = set()
    for name in lake_files(lake_table(OPENF1, "location")):
        location.add(partition_values(name).get("session_key"))
    circuit_of = {
        r["meeting_key"]: r["circuit_key"]
        for r in bronze_rows(track.SOURCE, SEGMENTS_ENDPOINT, ["meeting_key", "circuit_key", "method"])
        if r["method"] == LAYOUT_METHOD
    }
    layout_of = layout_ids(bronze_table(track.SOURCE, CENTERLINE_ENDPOINT, ["meeting_key", "point", "x_m", "y_m", "method"],
                                        method=LAYOUT_METHOD))
    races, others = [], []
    for r in bronze_rows(OPENF1, "sessions", ["session_key", "meeting_key", "year", "payload"]):
        payload = json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"]
        meeting = r["meeting_key"]
        if r["session_key"] not in location or meeting not in layout_of:
            continue
        sessions = races if payload.get("session_name") == _RACE else others
        sessions.append({"session_key": r["session_key"], "meeting_key": meeting, "year": r["year"],
                         "circuit_key": circuit_of[meeting], "layout_id": layout_of[meeting],
                         "date_start": payload.get("date_start") or ""})
    builds = build_sessions(races, others)

    existing = {}
    for name, metadata in lake_files_metadata(lake_table(track.SOURCE, OUTLINE_ENDPOINT)).items():
        keys = partition_values(name)
        existing[(keys["year"], keys.get("meeting_key"))] = metadata
    forced = {int(m) for m in params["meeting_keys"] or []}
    unknown = forced - {b["meeting_key"] for b in builds}
    if unknown:
        raise AirflowFailException(f"meeting_keys with no race to build an outline from: {sorted(unknown)}")
    done = {b["session_key"] for b in builds
            if any(existing.get((b["year"], b["meeting_key"])) == _metadata_of(b, k) for k in _sessions_of(b))}
    if params["rebuild_all"]:
        todo = builds
    else:
        due = sorted((b for b in builds if b["meeting_key"] not in forced and b["session_key"] not in done),
                     key=lambda b: b["session_key"], reverse=True)
        todo = [b for b in builds if b["meeting_key"] in forced] + due[:params["max_builds"]]
    print(f"{len(races)} races with positions, {len(builds)} outlines to have, {len(done)} built with {METHOD}, "
          f"{len(todo)} to build" + (" (rebuild_all)" if params["rebuild_all"] else ""))
    return todo


# CPU-bound in the worker, like track_crossings: a few at a time.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=2, **declare(
    flow(OUTLINE_ENDPOINT,
         [Lake(lake_table(OPENF1, "location")), Bronze(track.SOURCE, SEGMENTS_ENDPOINT), Bronze(track.SOURCE, CENTERLINE_ENDPOINT)],
         [Lake(lake_table(track.SOURCE, OUTLINE_ENDPOINT))]),
    inlets=[OPENF1_LAKE_FACTS, TRACK_SEGMENTS],
))
def build(race):
    """Builds from the season's first race on the layout, or else the first of its fallbacks that can be built.

    They all share the layout_id, so the first race's meeting gives the geometry
    and names the file either way.
    """
    meeting, year = race["meeting_key"], race["year"]
    get_current_context()["label"] = f"{year} circuit {race['circuit_key']} session {race['session_key']}"
    line = bronze_table(track.SOURCE, CENTERLINE_ENDPOINT, _CENTERLINE_COLUMNS, meeting_key=meeting,
                        method=LAYOUT_METHOD)
    segments = bronze_table(track.SOURCE, SEGMENTS_ENDPOINT, _SEGMENTS_COLUMNS, meeting_key=meeting,
                            method=LAYOUT_METHOD)
    failures = []
    for key in _sessions_of(race):
        location = read_lake_file(lake_name(OPENF1, "location", year, session_key=key), _LOCATION_COLUMNS)
        alignment, aligned = session_alignment(location, line, segments, [], session_key=key, meeting_key=meeting)
        try:
            outline, (gap, stretch, on_track) = build_outline(location, line, segments, alignment, session_key=key)
        except ValueError as e:
            print(f"session {key}: no outline: {e}")
            failures.append(str(e))
            continue
        row = aligned.to_pylist()[0]
        print(f"session {key}: MultiViewer gap {row['gap_m']} m, worst stretch {row['stretch_gap_m']} m "
              f"({row['origin']} alignment); outline gap {gap:.2f} m, worst stretch {stretch:.2f} m, "
              f"{on_track:.1%} on track; lap {outline['layout_lap_length_m'][0]} -> {outline['lap_length_m'][0]} m")
        name = lake_name(track.SOURCE, OUTLINE_ENDPOINT, year, meeting_key=meeting)
        return [write_and_upload(outline, name, metadata=_metadata_of(race, key))]
    raise AirflowSkipException(f"no outline from any of {len(failures)} sessions: {failures}")


# all_done: publish what did upload even if some builds failed.
@task(outlets=[TRACK_LAKE_OUTLINE], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(TRACK_LAKE_OUTLINE, uploads, outlet_events)


@task
def all_built(uploads):
    """Upstream-fails when any build did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="track_outline",
    schedule=OPENF1_LAKE_FACTS | TRACK_SEGMENTS,
    default_args={"retries": 2},
    tags=["f1", "track"],
    max_active_runs=1,
    params={
        "meeting_keys": Param(None, type=["array", "null"],
                              description="Build the outlines whose race is in these meetings, even if built (on top of max_builds)"),
        "max_builds": Param(100, type="integer", minimum=0, description="Most due outlines to build this run, newest first, besides meeting_keys (0 = only those)"),
        "rebuild_all": Param(False, type="boolean", description="Build every outline again, not only meeting_keys, ignoring max_builds"),
    },
)
def track_outline():
    uploads = build.expand(race=select_builds())
    publish_lake_update_task(uploads)
    all_built(uploads)


track_outline()
