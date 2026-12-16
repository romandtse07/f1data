"""
## MultiViewer track segments

Splits every meeting's track layout into corners and straights (f1data.multiviewer.track_segments)
and writes them to **bronze_multiviewer.track_segments**, a native BigQuery table, not a lake one.
The smoothed centerline their distances are measured along goes to **bronze_multiviewer.track_centerline**,
one row per metre or so of each lap, for placing telemetry on the same scale.

Reads all layouts from bronze_multiviewer.track_layout and replaces both tables each run:
they're small (thousands of segments, under a million centerline points), and a change to
the method (`METHOD`) then reaches every meeting.

Runs after any multiviewer_track_layout_extract run that wrote layouts
(the multiviewer_lake_track_layout asset), and by hand.

A layout that can't be split is left out of both and fails the run after the rest are written.
Publishes multiviewer_track_segments when the tables are written, for multiviewer_track_crossings.
"""

import json

import pyarrow as pa
from airflow.sdk import dag, task
from airflow.sdk.exceptions import AirflowFailException
from include.gcloud_bronze import bronze_rows, replace_bronze_table
from include.lake_assets import (
    MULTIVIEWER_LAKE_TRACK_LAYOUT,
    MULTIVIEWER_TRACK_SEGMENTS,
)

from f1data import multiviewer
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT
from f1data.multiviewer.track_segments import (
    CENTERLINE_ENDPOINT,
    CENTERLINE_SCHEMA,
    SEGMENTS_ENDPOINT,
    SEGMENTS_SCHEMA,
    centerline_table,
    segments_table,
)

_LAYOUT_COLUMNS = ["meeting_key", "circuit_key", "layout_year", "payload"]


@task(inlets=[MULTIVIEWER_LAKE_TRACK_LAYOUT], outlets=[MULTIVIEWER_TRACK_SEGMENTS])
def build_segments():
    layouts = bronze_rows(multiviewer.SOURCE, LAYOUT_ENDPOINT, _LAYOUT_COLUMNS)
    segments, centerlines, failed = [], [], {}
    for row in sorted(layouts, key=lambda r: r["meeting_key"]):
        try:
            # Both or neither, so every meeting in one table is in the other.
            pair = segments_table(row), centerline_table(row)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            failed[row["meeting_key"]] = f"{type(e).__name__}: {e}"
            continue
        segments.append(pair[0])
        centerlines.append(pair[1])
    if not segments:
        raise AirflowFailException(f"no layout could be split ({len(layouts)} read): {failed}")
    rows = replace_bronze_table(multiviewer.SOURCE, SEGMENTS_ENDPOINT, pa.concat_tables(segments).cast(SEGMENTS_SCHEMA))
    points = replace_bronze_table(
        multiviewer.SOURCE, CENTERLINE_ENDPOINT, pa.concat_tables(centerlines).cast(CENTERLINE_SCHEMA)
    )
    print(f"{len(segments)} of {len(layouts)} layouts split, {rows} segments and {points} centerline points written")
    if failed:
        raise AirflowFailException(f"layouts not split, left out of the table: {failed}")


@dag(
    doc_md=__doc__,
    dag_id="multiviewer_track_segments",
    schedule=MULTIVIEWER_LAKE_TRACK_LAYOUT,
    default_args={"retries": 2},
    tags=["f1", "multiviewer"],
    max_active_runs=1,
)
def multiviewer_track_segments():
    build_segments()


multiviewer_track_segments()
