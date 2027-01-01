"""
## Track crossings

Times every pass of a segment boundary in a session, per driver: OpenF1 location and car_data
placed on the meeting's centerline of `METHOD` (f1data.track.crossings): the outline's,
built from a session's own positions where there is one, else MultiViewer's (track_segments). Writes one
file per session: track/crossings/year=YYYY/session_key=N/part-0.parquet
(bronze.track__crossings in BigQuery). dbt assigns laps and segment times from it.

Positions are first moved into the centerline's frame where OpenF1's differs (f1data.track.alignment):
each session starts from the correction last fitted for its circuit and layout (bronze.track__alignment),
checks it against its own positions, and fits a new one if it no longer holds. What it applied goes to
track/alignment/year=YYYY/session_key=N/part-0.parquet, next to the crossings file, so a discrepancy is
patched in the first session that shows it and later sessions start from the patch.

A session is due when it has a location file, its meeting has a centerline and segments of the
current `METHOD` (bronze.track__segments), and it has no crossings file computed with
that method yet (the file's `method` metadata) or no alignment file for its meeting's current
layout (the file's `layout_id` metadata): so a layout MultiViewer redraws, or sessions computed
before alignment existed, are checked again by themselves. A session due only for its alignment
keeps its crossings when they were computed on the same layout with the correction it gets (the
crossings file's `layout_id` and `alignment` metadata; uncorrected before alignment existed): only
its alignment file is written.
At most `max_sessions` per run, newest first. Forced sessions always compute both:
- `session_keys`: these sessions, even if done (they don't count toward `max_sessions`)
- `meeting_keys`: every session of these meetings, likewise
- `recompute_all`: every session in scope, e.g. after segments start and end elsewhere on the same layouts, which
  makes nothing due by itself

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
    IDENTITY,
    alignment_key,
    layout_id,
    layout_ids,
    session_alignment,
)
from f1data.track.crossings import CROSSINGS_ENDPOINT, session_crossings
from f1data.track.outline import METHOD
from f1data.track.segments import CENTERLINE_ENDPOINT, SEGMENTS_ENDPOINT

_LOCATION_COLUMNS = ["date", "driver_number", "x", "y"]
_CAR_COLUMNS = ["date", "driver_number", "speed"]
_CENTERLINE_COLUMNS = ["point", "x_m", "y_m", "s_m", "heading_rad", "lap_length_m", "method"]
_SEGMENTS_COLUMNS = ["segment", "start_m", "circuit_key", "layout_year", "method"]


# What alignment.starting_correction reads: few columns, so ones added later don't need the table rebuilt.
_PRIOR_COLUMNS = ["session_key", "circuit_key", "layout_id", "origin", "aligned", "dx_m", "dy_m", "rotation_rad"]


def _computed_with(layout: str | None, alignment: str) -> str:
    """What a session's crossings were computed with: its layout_id and alignment_key."""
    return f"{layout} {alignment}"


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
    Lake(lake_table(track.SOURCE, CROSSINGS_ENDPOINT)), Lake(lake_table(track.SOURCE, ALIGNMENT_ENDPOINT)),
]))
def select_sessions(params=None):
    location = _session_files("location")
    car_data = _session_files("car_data")
    meeting_of = {r["session_key"]: r["meeting_key"] for r in bronze_rows(OPENF1, "sessions", ["session_key", "meeting_key"])}
    with_lines = {
        r["meeting_key"] for r in bronze_rows(track.SOURCE, SEGMENTS_ENDPOINT, ["meeting_key", "method"])
        if r["method"] == METHOD
    }
    in_scope = {k for k in location if meeting_of.get(k) in with_lines}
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
    crossings = _session_metadata(CROSSINGS_ENDPOINT)
    alignments = _session_metadata(ALIGNMENT_ENDPOINT)
    # The layout and correction each session's crossings (of METHOD) were computed with. Crossings from
    # before alignment existed (no alignment file either) are uncorrected on today's layout; any others
    # that don't say are unknown (None), so they're computed again when due.
    computed_with = {}
    for k, m in crossings.items():
        if m.get("method") != METHOD:
            continue
        if "alignment" in m:
            computed_with[k] = _computed_with(m.get("layout_id"), m["alignment"])
        elif k not in alignments:
            computed_with[k] = _computed_with(layout_of.get(meeting_of.get(k)), alignment_key(IDENTITY))
        else:
            computed_with[k] = None
    aligned = {k for k, m in alignments.items() if m.get("layout_id") == layout_of.get(meeting_of.get(k))}
    done = set(computed_with) & aligned
    due = sorted(in_scope if params["recompute_all"] else in_scope - done, reverse=True)
    due = [k for k in due if k not in forced][:params["max_sessions"]]
    todo = sorted(forced) + due
    print(f"{len(in_scope)} sessions in scope, {len(done & in_scope)} done with {METHOD} and their layout's alignment, "
          f"{len(todo)} to compute"
          + (" (recompute_all)" if params["recompute_all"] else ""))
    return [
        {"session_key": k, "meeting_key": meeting_of[k], "year": location[k], "has_car_data": k in car_data,
         "forced": k in forced or params["recompute_all"], "computed_with": computed_with.get(k)}
        for k in todo
    ]


# CPU-bound in the worker: a few at a time leave room for the extracts.
@task(
    map_index_template="{{ label }}",
    max_active_tis_per_dag=4,
    **declare(
        flow(CROSSINGS_ENDPOINT,
             [Lake(lake_table(OPENF1, "location")), Lake(lake_table(OPENF1, "car_data")), Bronze(track.SOURCE, SEGMENTS_ENDPOINT),
              Bronze(track.SOURCE, CENTERLINE_ENDPOINT), Bronze(track.SOURCE, ALIGNMENT_ENDPOINT)],
             [Lake(lake_table(track.SOURCE, CROSSINGS_ENDPOINT)), Lake(lake_table(track.SOURCE, ALIGNMENT_ENDPOINT))]),
        inlets=[OPENF1_LAKE_FACTS, TRACK_SEGMENTS],
    ),
)
def compute_crossings(session):
    key, meeting, year = session["session_key"], session["meeting_key"], session["year"]
    get_current_context()["label"] = f"{year} session {key}"
    location = read_lake_file(lake_name(OPENF1, "location", year, session_key=key), _LOCATION_COLUMNS)
    line = bronze_table(track.SOURCE, CENTERLINE_ENDPOINT, _CENTERLINE_COLUMNS, meeting_key=meeting, method=METHOD)
    segments = bronze_table(track.SOURCE, SEGMENTS_ENDPOINT, _SEGMENTS_COLUMNS, meeting_key=meeting, method=METHOD)
    layout = layout_id(line)
    prior = _prior_alignments(segments["circuit_key"][0].as_py(), layout)
    alignment, aligned = session_alignment(location, line, segments, prior, session_key=key, meeting_key=meeting)
    row = aligned.to_pylist()[0]
    print(f"session {key}: alignment {row['origin']} (from session {row['fitted_session_key']}), "
          f"median gap {row['raw_gap_m']} m -> {row['gap_m']} m" + ("" if row["aligned"] else ", NOT aligned"))
    alignment_name = lake_name(track.SOURCE, ALIGNMENT_ENDPOINT, year, session_key=key)
    alignment_metadata = {"layout_id": layout}
    computed_with = _computed_with(layout, alignment_key(alignment))
    if not session["forced"] and session["computed_with"] == computed_with:
        print(f"session {key}: crossings already computed on this layout with this correction, kept")
        return [write_and_upload(aligned, alignment_name, metadata=alignment_metadata)]

    car_data = None
    if session["has_car_data"]:
        car_data = read_lake_file(lake_name(OPENF1, "car_data", year, session_key=key), _CAR_COLUMNS)
    table = session_crossings(location, car_data, line, segments, session_key=key, meeting_key=meeting,
                              alignment=alignment)
    print(f"session {key}: {table.num_rows} passes")
    # Written even when empty, so the session counts as done; the metadata says with which method.
    name = lake_name(track.SOURCE, CROSSINGS_ENDPOINT, year, session_key=key)
    # Crossings first: the alignment file's layout_id is what marks the session done for this layout.
    return [write_and_upload(table, name, metadata={"method": METHOD, "layout_id": layout, "alignment": alignment_key(alignment)}),
            write_and_upload(aligned, alignment_name, metadata=alignment_metadata)]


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
