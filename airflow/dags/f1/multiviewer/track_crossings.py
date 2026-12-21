"""
## MultiViewer track crossings

Times every pass of a segment boundary in a session, per driver: OpenF1 location and car_data
placed on the meeting's MultiViewer centerline (f1data.multiviewer.track_crossings). Writes one
file per session: multiviewer/track_crossings/year=YYYY/session_key=N/part-0.parquet
(bronze_multiviewer.track_crossings in BigQuery). dbt assigns laps and segment times from it.

Positions are first moved into the centerline's frame where OpenF1's differs (f1data.multiviewer.track_alignment):
each session starts from the correction last fitted for its circuit and layout (bronze_multiviewer.track_alignment),
checks it against its own positions, and fits a new one if it no longer holds. What it applied goes to
multiviewer/track_alignment/year=YYYY/session_key=N/part-0.parquet, next to the crossings file, so a discrepancy is
patched in the first session that shows it and later sessions start from the patch.

A session is due when it has a location file, its meeting has a centerline and segments of the
current `METHOD` (bronze_multiviewer.track_segments), and it has no crossings file computed with
that method yet (the file's `method` metadata) or no alignment file for its meeting's current
layout (the file's `layout_id` metadata): so a layout MultiViewer redraws, or sessions computed
before alignment existed, are computed again by themselves. At most `max_sessions` per run,
newest first. To compute again:
- `session_keys`: these sessions, even if done (they don't count toward `max_sessions`)
- `meeting_keys`: every session of these meetings, likewise
- `recompute_all`: every session in scope, e.g. after the segments changed for a re-pulled layout

Runs after any f1_fact_extract run that wrote files and any multiviewer_track_segments run, and
by hand. Publishes multiviewer_lake_track_crossings when it writes files, so the BigQuery
external table gets made.
"""

from airflow.sdk import Param, dag, get_current_context, task
from google.api_core.exceptions import NotFound
from include.gcloud_bronze import bronze_rows, bronze_table
from include.gcloud_lake import (
    lake_files,
    lake_files_metadata,
    read_lake_file,
    write_and_upload,
)
from include.lake_assets import (
    MULTIVIEWER_LAKE_TRACK_CROSSINGS,
    MULTIVIEWER_TRACK_SEGMENTS,
    OPENF1_LAKE_FACTS,
    publish_lake_update,
)

from f1data import multiviewer
from f1data.lake import lake_name, lake_table, partition_values
from f1data.multiviewer.track_alignment import (
    ALIGNMENT_ENDPOINT,
    ALIGNMENT_SCHEMA,
    layout_id,
    layout_ids,
    session_alignment,
)
from f1data.multiviewer.track_crossings import CROSSINGS_ENDPOINT, session_crossings
from f1data.multiviewer.track_segments import (
    CENTERLINE_ENDPOINT,
    METHOD,
    SEGMENTS_ENDPOINT,
)
from f1data.openf1 import SOURCE as OPENF1

_LOCATION_COLUMNS = ["date", "driver_number", "x", "y"]
_CAR_COLUMNS = ["date", "driver_number", "speed"]
_CENTERLINE_COLUMNS = ["point", "x_m", "y_m", "s_m", "heading_rad", "lap_length_m", "method"]
_SEGMENTS_COLUMNS = ["segment", "start_m", "circuit_key", "layout_year", "method"]


def _prior_alignments(circuit_key: int, layout: str) -> list[dict]:
    """Rows of bronze_multiviewer.track_alignment for this circuit and layout; none before the table exists."""
    try:
        rows = bronze_table(multiviewer.SOURCE, ALIGNMENT_ENDPOINT, ALIGNMENT_SCHEMA.names,
                            circuit_key=circuit_key, layout_id=layout)
    except NotFound:
        return []
    return rows.to_pylist()


def _sessions_with(endpoint: str, key: str, ok) -> set[int]:
    """Sessions whose MultiViewer file for this endpoint has metadata `key` that ok(session_key, value) accepts."""
    found = set()
    for name, metadata in lake_files_metadata(lake_table(multiviewer.SOURCE, endpoint)).items():
        keys = partition_values(name)
        if "session_key" in keys and ok(keys["session_key"], metadata.get(key)):
            found.add(keys["session_key"])
    return found


def _session_files(endpoint: str) -> dict[int, int]:
    """session_key: year of every per-session file an OpenF1 fact endpoint has in the lake."""
    found = {}
    for name in lake_files(lake_table(OPENF1, endpoint)):
        keys = partition_values(name)
        if "session_key" in keys:
            found[keys["session_key"]] = keys["year"]
    return found


@task
def select_sessions(params=None):
    location = _session_files("location")
    car_data = _session_files("car_data")
    meeting_of = {r["session_key"]: r["meeting_key"] for r in bronze_rows(OPENF1, "sessions", ["session_key", "meeting_key"])}
    with_lines = {
        r["meeting_key"] for r in bronze_rows(multiviewer.SOURCE, SEGMENTS_ENDPOINT, ["meeting_key", "method"])
        if r["method"] == METHOD
    }
    in_scope = {k for k in location if meeting_of.get(k) in with_lines}
    forced = {int(k) for k in params["session_keys"] or []}
    unknown = forced - in_scope
    if unknown:
        raise ValueError(f"session_keys without location data or a {METHOD} centerline: {sorted(unknown)}")
    meetings = {int(m) for m in params["meeting_keys"] or []}
    unknown = meetings - {meeting_of[k] for k in in_scope}
    if unknown:
        raise ValueError(f"meeting_keys with no session with location data and a {METHOD} centerline: {sorted(unknown)}")
    forced |= {k for k in in_scope if meeting_of[k] in meetings}

    columns = ["meeting_key", "point", "x_m", "y_m", "method"]
    layout_of = layout_ids(bronze_table(multiviewer.SOURCE, CENTERLINE_ENDPOINT, columns, method=METHOD))
    computed = _sessions_with(CROSSINGS_ENDPOINT, "method", lambda k, v: v == METHOD)
    aligned = _sessions_with(ALIGNMENT_ENDPOINT, "layout_id", lambda k, v: v == layout_of.get(meeting_of.get(k)))
    done = computed & aligned
    due = sorted(in_scope if params["recompute_all"] else in_scope - done, reverse=True)
    due = [k for k in due if k not in forced][:params["max_sessions"]]
    todo = sorted(forced) + due
    print(f"{len(in_scope)} sessions in scope, {len(done & in_scope)} done with {METHOD} and their layout's alignment, "
          f"{len(todo)} to compute"
          + (" (recompute_all)" if params["recompute_all"] else ""))
    return [
        {"session_key": k, "meeting_key": meeting_of[k], "year": location[k], "has_car_data": k in car_data}
        for k in todo
    ]


# CPU-bound in the worker: a few at a time leave room for the extracts.
@task(
    map_index_template="{{ label }}",
    max_active_tis_per_dag=4,
    inlets=[OPENF1_LAKE_FACTS, MULTIVIEWER_TRACK_SEGMENTS],
)
def compute_crossings(session):
    key, meeting, year = session["session_key"], session["meeting_key"], session["year"]
    get_current_context()["label"] = f"{year} session {key}"
    location = read_lake_file(lake_name(OPENF1, "location", year, session_key=key), _LOCATION_COLUMNS)
    car_data = None
    if session["has_car_data"]:
        car_data = read_lake_file(lake_name(OPENF1, "car_data", year, session_key=key), _CAR_COLUMNS)
    line = bronze_table(multiviewer.SOURCE, CENTERLINE_ENDPOINT, _CENTERLINE_COLUMNS, meeting_key=meeting, method=METHOD)
    segments = bronze_table(multiviewer.SOURCE, SEGMENTS_ENDPOINT, _SEGMENTS_COLUMNS, meeting_key=meeting, method=METHOD)
    layout = layout_id(line)
    prior = _prior_alignments(segments["circuit_key"][0].as_py(), layout)
    alignment, aligned = session_alignment(location, line, segments, prior, session_key=key, meeting_key=meeting)
    row = aligned.to_pylist()[0]
    print(f"session {key}: alignment {row['origin']} (from session {row['fitted_session_key']}), "
          f"median gap {row['raw_gap_m']} m -> {row['gap_m']} m" + ("" if row["aligned"] else ", NOT aligned"))
    table = session_crossings(location, car_data, line, segments, session_key=key, meeting_key=meeting,
                              alignment=alignment)
    print(f"session {key}: {table.num_rows} passes")
    # Written even when empty, so the session counts as done; the metadata says with which method.
    name = lake_name(multiviewer.SOURCE, CROSSINGS_ENDPOINT, year, session_key=key)
    alignment_name = lake_name(multiviewer.SOURCE, ALIGNMENT_ENDPOINT, year, session_key=key)
    # Crossings first: the alignment file's layout_id is what marks the session done for this layout.
    return [write_and_upload(table, name, metadata={"method": METHOD}),
            write_and_upload(aligned, alignment_name, metadata={"layout_id": layout})]


# all_done: publish what did upload even if some sessions failed.
@task(outlets=[MULTIVIEWER_LAKE_TRACK_CROSSINGS], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(MULTIVIEWER_LAKE_TRACK_CROSSINGS, uploads, outlet_events)


@task
def all_sessions_computed(uploads):
    """Upstream-fails when any session did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="multiviewer_track_crossings",
    schedule=OPENF1_LAKE_FACTS | MULTIVIEWER_TRACK_SEGMENTS,
    default_args={"retries": 2},
    tags=["f1", "multiviewer"],
    max_active_runs=1,
    params={
        "session_keys": Param(None, type=["array", "null"],
                              description="Compute these sessions even if done (on top of max_sessions)"),
        "meeting_keys": Param(None, type=["array", "null"],
                              description="Compute every session of these meetings even if done (on top of max_sessions)"),
        "max_sessions": Param(50, type="integer", minimum=0,
                              description="Most due sessions to compute this run, newest first"),
        "recompute_all": Param(False, type="boolean", description="Treat every session in scope as due"),
    },
)
def multiviewer_track_crossings():
    uploads = compute_crossings.expand(session=select_sessions())
    publish_lake_update_task(uploads)
    all_sessions_computed(uploads)


multiviewer_track_crossings()
