"""
## Track segments

Splits every meeting's track layout into corners, kinks and straights (f1data.track.segments)
and writes them to **bronze.track__segments**, a native BigQuery table, not a lake one.
The smoothed centerline their distances are measured along goes to **bronze.track__centerline**,
one row per metre or so of each lap, for placing telemetry on the same scale.

Both tables hold two methods per meeting:
- segments.METHOD: MultiViewer's outline, as drawn.
- outline.METHOD: the same segments on a centerline built from a session's positions
  (track_outline), of the meeting's circuit and MultiViewer layout, from its own season
  or else the nearest (outline.choose_outline). With none yet, MultiViewer's geometry
  under that method, so every meeting has both.

Reads all layouts from bronze.multiviewer__track_layout, those we drew from bronze.track__drawn_layout
for meetings MultiViewer has none for, and the outlines' metadata from the lake,
and replaces both tables each run: they're small (thousands of segments, a centerline point per
metre of each lap and method), and a change to a method then reaches every meeting.

Runs after any multiviewer_track_layout_extract run that wrote layouts
(the multiviewer_lake_track_layout asset), any track_drawn_layout run that drew some, any
track_outline run that wrote outlines, and by hand.

A layout that can't be split is left out of both and fails the run after the rest are written;
an outline that can't be used gets MultiViewer's geometry instead, and fails the run likewise.
Publishes track_segments when the tables are written, for track_crossings.
"""

import json

import pyarrow as pa
from airflow.sdk import dag, task
from airflow.sdk.exceptions import AirflowFailException
from google.api_core.exceptions import NotFound
from include.lineage import Bronze, Lake, declare, flow
from include.gcloud_bronze import bronze_rows, replace_bronze_table
from include.gcloud_lake import lake_files_metadata, read_lake_file
from include.lake_assets import (
    MULTIVIEWER_LAKE_TRACK_LAYOUT,
    TRACK_LAKE_DRAWN_LAYOUT,
    TRACK_LAKE_OUTLINE,
    TRACK_SEGMENTS,
)

from f1data import multiviewer, track
from f1data.lake import lake_table, partition_values
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT
from f1data.openf1 import SOURCE as OPENF1
from f1data.track.alignment import layout_id
from f1data.track.drawn_layout import DRAWN_LAYOUT_ENDPOINT, with_drawn
from f1data.track.outline import (
    METHOD as OUTLINE_METHOD,
)
from f1data.track.outline import (
    OUTLINE_ENDPOINT,
    choose_outline,
    fallback_tables,
    outline_tables,
)
from f1data.track.segments import (
    CENTERLINE_ENDPOINT,
    CENTERLINE_SCHEMA,
    SEGMENTS_ENDPOINT,
    SEGMENTS_SCHEMA,
    centerline_table,
    segments_table,
)

_LAYOUT_COLUMNS = ["meeting_key", "circuit_key", "layout_year", "payload"]


def _drawn_layouts() -> list[dict]:
    """Every layout we drew; none before the table exists."""
    try:
        return bronze_rows(track.SOURCE, DRAWN_LAYOUT_ENDPOINT, _LAYOUT_COLUMNS)
    except NotFound:
        return []


def _outlines() -> list[dict]:
    """Every outline of outline.METHOD in the lake, from its file's metadata: name, year, circuit_key, layout_id, session_key."""
    found = []
    for name, metadata in lake_files_metadata(lake_table(track.SOURCE, OUTLINE_ENDPOINT)).items():
        if metadata.get("method") != OUTLINE_METHOD:
            continue
        try:
            found.append({"name": name, "year": partition_values(name)["year"], "layout_id": metadata["layout_id"],
                          "circuit_key": int(metadata["circuit_key"]), "session_key": int(metadata["session_key"])})
        except (KeyError, ValueError, TypeError) as e:
            print(f"{name}: unreadable metadata, not used: {type(e).__name__}: {e}")
    return found


@task(**declare(
    flow(SEGMENTS_ENDPOINT,
         [Bronze(multiviewer.SOURCE, LAYOUT_ENDPOINT), Bronze(track.SOURCE, DRAWN_LAYOUT_ENDPOINT), Bronze(OPENF1, "meetings"),
          Lake(lake_table(track.SOURCE, OUTLINE_ENDPOINT))],
         [Bronze(track.SOURCE, SEGMENTS_ENDPOINT), Bronze(track.SOURCE, CENTERLINE_ENDPOINT)]),
    inlets=[MULTIVIEWER_LAKE_TRACK_LAYOUT, TRACK_LAKE_DRAWN_LAYOUT, TRACK_LAKE_OUTLINE], outlets=[TRACK_SEGMENTS],
))
def build_segments():
    layouts = with_drawn(bronze_rows(multiviewer.SOURCE, LAYOUT_ENDPOINT, _LAYOUT_COLUMNS), _drawn_layouts())
    year_of = {r["meeting_key"]: r["year"] for r in bronze_rows(OPENF1, "meetings", ["meeting_key", "year"])}
    outlines, read = _outlines(), {}
    segments, centerlines, failed, unmapped = [], [], {}, {}
    used = 0
    for row in sorted(layouts, key=lambda r: r["meeting_key"]):
        try:
            # Both or neither, so every meeting in one table is in the other.
            pair = segments_table(row), centerline_table(row)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            failed[row["meeting_key"]] = f"{type(e).__name__}: {e}"
            continue
        chosen = choose_outline(outlines, row["circuit_key"], layout_id(pair[1]), year_of.get(row["meeting_key"]))
        telemetry = None
        if chosen is not None:
            # Any failure falls back to MultiViewer's geometry, so one bad file can't stop both tables.
            try:
                if chosen["name"] not in read:
                    read[chosen["name"]] = read_lake_file(chosen["name"])
                line, segs = outline_tables(read[chosen["name"]], pair[1], pair[0])
                telemetry = segs, line
                used += 1
            except Exception as e:  # noqa: BLE001 - any failure falls back
                unmapped[row["meeting_key"]] = f"{chosen['name']}: {type(e).__name__}: {e}"
        if telemetry is None:
            line, segs = fallback_tables(pair[1], pair[0])
            telemetry = segs, line
        segments += [pair[0], telemetry[0]]
        centerlines += [pair[1], telemetry[1]]
    if not segments:
        raise AirflowFailException(f"no layout could be split ({len(layouts)} read): {failed}")
    rows = replace_bronze_table(track.SOURCE, SEGMENTS_ENDPOINT, pa.concat_tables(segments).cast(SEGMENTS_SCHEMA))
    points = replace_bronze_table(
        track.SOURCE, CENTERLINE_ENDPOINT, pa.concat_tables(centerlines).cast(CENTERLINE_SCHEMA)
    )
    print(f"{len(segments) // 2} of {len(layouts)} layouts split, {used} on a {OUTLINE_METHOD} outline "
          f"({len(read)} outlines), {rows} segments and {points} centerline points written")
    if failed:
        raise AirflowFailException(f"layouts not split, left out of the table: {failed}")
    if unmapped:
        raise AirflowFailException(f"outlines that couldn't be used, MultiViewer's geometry written instead: {unmapped}")


@dag(
    doc_md=__doc__,
    dag_id="track_segments",
    schedule=MULTIVIEWER_LAKE_TRACK_LAYOUT | TRACK_LAKE_DRAWN_LAYOUT | TRACK_LAKE_OUTLINE,
    default_args={"retries": 2},
    tags=["f1", "track"],
    max_active_runs=1,
)
def track_segments():
    build_segments()


track_segments()
