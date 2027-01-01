"""
## Track crossings

Times every pass of a segment boundary in a session, per driver, in two steps, each writing one file per session:

1. **Placing** (f1data.track.placements), most of the work: where OpenF1's positions are round the lap, on the
   meeting's centerline of `METHOD`: the outline's, built from a session's own positions where there is one, else
   MultiViewer's (track_segments). track/placements/year=YYYY/session_key=N/part-0.parquet.
2. **Timing** (f1data.track.crossings): when each car passed each segment's start, from the placements and car_data.
   track/crossings/year=YYYY/session_key=N/part-0.parquet (bronze.track__crossings in BigQuery). dbt assigns
   laps and segment times from it.

Positions are first moved into the centerline's frame where OpenF1's differs (f1data.track.alignment):
each session starts from the correction last fitted for its circuit and layout (bronze.track__alignment),
checks it against its own positions, and fits a new one if it no longer holds. What it applied goes to
track/alignment/year=YYYY/session_key=N/part-0.parquet, next to the crossings file, so a discrepancy is
patched in the first session that shows it and later sessions start from the patch.

In scope is a session with a location file, whose meeting has a centerline and segments of `METHOD`. What each
file was made with is its metadata, so a session is due by itself when:
- **placing and timing:** it has no placements, or no alignment file, for its meeting's current layout (`layout_id`: one
  MultiViewer redraws, an outline built again), or they were placed another way (`placing`: placements.PLACING).
- **timing only,** from the placements it has: its crossings aren't from those placements, or the segments start
  elsewhere now (`boundaries`: crossings.boundaries_id). Segments renamed or given another kind make nothing due.

At most `max_sessions` per run, newest first. Forced sessions do both steps:
- `session_keys`: these sessions, even if done (they don't count toward `max_sessions`)
- `meeting_keys`: every session of these meetings, likewise
- `recompute_all`: every session in scope, e.g. after a change to the timing (position.crossing_times), which makes
  nothing due by itself

Runs after any f1_fact_extract run that wrote files and any track_segments run, and
by hand. Publishes track_lake_crossings when it writes files, so the BigQuery
external table gets made.
"""

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from google.api_core.exceptions import NotFound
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
    TRACK_LAKE_CROSSINGS,
    TRACK_SEGMENTS,
    publish_lake_update,
)

from f1data import track
from f1data.lake import lake_name, lake_table, partition_values
from f1data.openf1 import SOURCE as OPENF1
from f1data.track.alignment import (
    ALIGNMENT_ENDPOINT,
    layout_id,
    layout_ids,
    session_alignment,
)
from f1data.track.crossings import (
    CROSSINGS_ENDPOINT,
    boundaries_id,
    boundaries_ids,
    crossings_metadata,
    session_crossings,
)
from f1data.track.outline import METHOD
from f1data.track.placements import (
    PLACEMENTS_ENDPOINT,
    PLACING,
    placements_metadata,
    session_placements,
)
from f1data.track.segments import CENTERLINE_ENDPOINT, SEGMENTS_ENDPOINT

_LOCATION_COLUMNS = ["date", "driver_number", "x", "y"]
_CAR_COLUMNS = ["date", "driver_number", "speed"]
_CENTERLINE_COLUMNS = ["point", "x_m", "y_m", "s_m", "heading_rad", "lap_length_m", "method"]
_SEGMENTS_COLUMNS = ["segment", "start_m", "circuit_key", "layout_year", "method"]


# What alignment.starting_correction reads: few columns, so ones added later don't need the table rebuilt.
_PRIOR_COLUMNS = ["session_key", "circuit_key", "layout_id", "origin", "aligned", "dx_m", "dy_m", "rotation_rad"]


def _prior_alignments(circuit_key: int, layout: str) -> list[dict]:
    """Rows of bronze.track__alignment for this circuit and layout; none before the table exists."""
    try:
        rows = bronze_table(track.SOURCE, ALIGNMENT_ENDPOINT, _PRIOR_COLUMNS,
                            circuit_key=circuit_key, layout_id=layout)
    except NotFound:
        return []
    return rows.to_pylist()


def _session_metadata(endpoint: str) -> dict[int, dict[str, str]]:
    """session_key: custom metadata of every per-session file a track endpoint has in the lake."""
    found = {}
    for name, metadata in lake_files_metadata(lake_table(track.SOURCE, endpoint)).items():
        keys = partition_values(name)
        if "session_key" in keys:
            found[keys["session_key"]] = metadata
    return found


def _session_files(endpoint: str) -> dict[int, int]:
    """session_key: year of every per-session file an OpenF1 fact endpoint has in the lake."""
    found = {}
    for name in lake_files(lake_table(OPENF1, endpoint)):
        keys = partition_values(name)
        if "session_key" in keys:
            found[keys["session_key"]] = keys["year"]
    return found


@task(**declare(checks=[
    Lake(lake_table(OPENF1, "location")), Lake(lake_table(OPENF1, "car_data")), Bronze(OPENF1, "sessions"),
    Bronze(track.SOURCE, SEGMENTS_ENDPOINT), Bronze(track.SOURCE, CENTERLINE_ENDPOINT),
    Lake(lake_table(track.SOURCE, PLACEMENTS_ENDPOINT)), Lake(lake_table(track.SOURCE, CROSSINGS_ENDPOINT)),
    Lake(lake_table(track.SOURCE, ALIGNMENT_ENDPOINT)),
]))
def select_sessions(params=None):
    location = _session_files("location")
    car_data = _session_files("car_data")
    meeting_of = {r["session_key"]: r["meeting_key"] for r in bronze_rows(OPENF1, "sessions", ["session_key", "meeting_key"])}
    boundaries_of = boundaries_ids([
        r for r in bronze_rows(track.SOURCE, SEGMENTS_ENDPOINT, ["meeting_key", "segment", "start_m", "method"])
        if r["method"] == METHOD
    ])
    in_scope = {k for k in location if meeting_of.get(k) in boundaries_of}
    forced = {int(k) for k in params["session_keys"] or []}
    unknown = forced - in_scope
    if unknown:
        raise AirflowFailException(f"session_keys without location data or a {METHOD} centerline: {sorted(unknown)}")
    meetings = {int(m) for m in params["meeting_keys"] or []}
    unknown = meetings - {meeting_of[k] for k in in_scope}
    if unknown:
        raise AirflowFailException(f"meeting_keys with no session with location data and a {METHOD} centerline: {sorted(unknown)}")
    forced |= {k for k in in_scope if meeting_of[k] in meetings}

    columns = ["meeting_key", "point", "x_m", "y_m", "method"]
    layout_of = layout_ids(bronze_table(track.SOURCE, CENTERLINE_ENDPOINT, columns, method=METHOD))
    alignments, placements, crossings = (
        _session_metadata(e) for e in (ALIGNMENT_ENDPOINT, PLACEMENTS_ENDPOINT, CROSSINGS_ENDPOINT))
    # The alignment file is written last: with the current layout, that run's placements and crossings are there too.
    placed, done = set(), set()
    for k in in_scope:
        layout = layout_of.get(meeting_of[k])
        made_with = placements.get(k, {})
        if made_with.get("placing") != PLACING or not (
                made_with.get("layout_id") == alignments.get(k, {}).get("layout_id") == layout):
            continue
        placed.add(k)
        if crossings.get(k) == crossings_metadata(METHOD, made_with, boundaries_of[meeting_of[k]]):
            done.add(k)
    due = sorted(in_scope if params["recompute_all"] else in_scope - done, reverse=True)
    due = [k for k in due if k not in forced][:params["max_sessions"]]
    todo = sorted(forced) + due
    # Forced ones are placed again too.
    timing_only = set() if params["recompute_all"] else (placed - forced) & set(todo)
    print(f"{len(in_scope)} sessions in scope, {len(done)} done, {len(todo)} to compute, {len(timing_only)} of them "
          "from the placements they have" + (" (recompute_all)" if params["recompute_all"] else ""))
    return [
        {"session_key": k, "meeting_key": meeting_of[k], "year": location[k], "has_car_data": k in car_data,
         "placed_with": placements[k] if k in timing_only else None}
        for k in todo
    ]


# CPU-bound in the worker: a few at a time leave room for the extracts.
@task(
    map_index_template="{{ label }}",
    max_active_tis_per_dag=4,
    **declare(
        flow(PLACEMENTS_ENDPOINT,
             [Lake(lake_table(OPENF1, "location")), Bronze(track.SOURCE, SEGMENTS_ENDPOINT),
              Bronze(track.SOURCE, CENTERLINE_ENDPOINT), Bronze(track.SOURCE, ALIGNMENT_ENDPOINT)],
             [Lake(lake_table(track.SOURCE, PLACEMENTS_ENDPOINT)), Lake(lake_table(track.SOURCE, ALIGNMENT_ENDPOINT))]),
        flow(CROSSINGS_ENDPOINT,
             [Lake(lake_table(track.SOURCE, PLACEMENTS_ENDPOINT)), Lake(lake_table(OPENF1, "car_data")),
              Bronze(track.SOURCE, SEGMENTS_ENDPOINT)],
             [Lake(lake_table(track.SOURCE, CROSSINGS_ENDPOINT))]),
        inlets=[OPENF1_LAKE_FACTS, TRACK_SEGMENTS],
    ),
)
def compute_crossings(session):
    key, meeting, year = session["session_key"], session["meeting_key"], session["year"]
    get_current_context()["label"] = f"{year} session {key}"
    line = bronze_table(track.SOURCE, CENTERLINE_ENDPOINT, _CENTERLINE_COLUMNS, meeting_key=meeting, method=METHOD)
    segments = bronze_table(track.SOURCE, SEGMENTS_ENDPOINT, _SEGMENTS_COLUMNS, meeting_key=meeting, method=METHOD)
    layout = layout_id(line)
    placements_name, crossings_name, alignment_name = (
        lake_name(track.SOURCE, e, year, session_key=key)
        for e in (PLACEMENTS_ENDPOINT, CROSSINGS_ENDPOINT, ALIGNMENT_ENDPOINT))
    uploads, aligned = [], None
    made_with = session["placed_with"]
    # The line can have been replaced since the sessions were selected.
    if made_with and made_with["layout_id"] == layout:
        placed = read_lake_file(placements_name)
        print(f"session {key}: {placed.num_rows} samples already placed on this layout")
    else:
        location = read_lake_file(lake_name(OPENF1, "location", year, session_key=key), _LOCATION_COLUMNS)
        prior = _prior_alignments(segments["circuit_key"][0].as_py(), layout)
        alignment, aligned = session_alignment(location, line, segments, prior, session_key=key, meeting_key=meeting)
        row = aligned.to_pylist()[0]
        print(f"session {key}: alignment {row['origin']} (from session {row['fitted_session_key']}), "
              f"median gap {row['raw_gap_m']} m -> {row['gap_m']} m" + ("" if row["aligned"] else ", NOT aligned"))
        placed = session_placements(location, line, session_key=key, meeting_key=meeting, alignment=alignment)
        made_with = placements_metadata(layout, alignment)
        uploads.append(write_and_upload(placed, placements_name, metadata=made_with))

    car_data = None
    if session["has_car_data"]:
        car_data = read_lake_file(lake_name(OPENF1, "car_data", year, session_key=key), _CAR_COLUMNS)
    table = session_crossings(placed, car_data, segments, session_key=key, meeting_key=meeting)
    print(f"session {key}: {table.num_rows} passes")
    # Written even when empty, so the session counts as done.
    uploads.append(write_and_upload(
        table, crossings_name, metadata=crossings_metadata(METHOD, made_with, boundaries_id(segments.to_pylist()))))
    # Last: its layout_id is what says the session was placed on this layout.
    if aligned is not None:
        uploads.append(write_and_upload(aligned, alignment_name, metadata={"layout_id": layout}))
    return uploads


# all_done: publish what did upload even if some sessions failed.
@task(outlets=[TRACK_LAKE_CROSSINGS], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(TRACK_LAKE_CROSSINGS, uploads, outlet_events)


@task
def all_sessions_computed(uploads):
    """Upstream-fails when any session did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="track_crossings",
    schedule=OPENF1_LAKE_FACTS | TRACK_SEGMENTS,
    default_args={"retries": 2},
    tags=["f1", "track"],
    max_active_runs=1,
    params={
        "session_keys": Param(None, type=["array", "null"],
                              description="Compute these sessions even if done (on top of max_sessions)"),
        "meeting_keys": Param(None, type=["array", "null"],
                              description="Compute every session of these meetings even if done (on top of max_sessions)"),
        "max_sessions": Param(50, type="integer", minimum=0,
                              description="Most due sessions to compute this run, newest first, besides the named ones "
                                          "(0 = only session_keys/meeting_keys)"),
        "recompute_all": Param(False, type="boolean",
                               description="Treat every session with location data as due, not only "
                                           "session_keys/meeting_keys (max_sessions still caps them)"),
    },
)
def track_crossings():
    uploads = compute_crossings.expand(session=select_sessions())
    publish_lake_update_task(uploads)
    all_sessions_computed(uploads)


track_crossings()
