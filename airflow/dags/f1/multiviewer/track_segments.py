"""
## MultiViewer track segments

Splits every meeting's track layout into corners and straights (f1data.multiviewer.track_segments)
and writes them to **bronze_multiviewer.track_segments**, a native BigQuery table, not a lake one.

Reads all layouts from bronze_multiviewer.track_layout and replaces the whole table each run:
it's a few thousand rows, and a change to the method (`METHOD`) then reaches every meeting.

Runs after any multiviewer_track_layout_extract run that wrote layouts
(the multiviewer_lake_track_layout asset), and by hand.

A layout that can't be split is left out and fails the run after the rest are written.
"""

import json

import pyarrow as pa
from airflow.sdk import dag, task
from airflow.sdk.exceptions import AirflowFailException
from include.gcloud_bronze import bronze_rows, replace_bronze_table
from include.lake_assets import MULTIVIEWER_LAKE_TRACK_LAYOUT

from f1data import multiviewer
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT
from f1data.multiviewer.track_segments import SEGMENTS_ENDPOINT, SEGMENTS_SCHEMA, segments_table

_LAYOUT_COLUMNS = ["meeting_key", "circuit_key", "layout_year", "payload"]


@task
def build_segments():
    layouts = bronze_rows(multiviewer.SOURCE, LAYOUT_ENDPOINT, _LAYOUT_COLUMNS)
    tables, failed = [], {}
    for row in sorted(layouts, key=lambda r: r["meeting_key"]):
        try:
            tables.append(segments_table(row))
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            failed[row["meeting_key"]] = f"{type(e).__name__}: {e}"
    if not tables:
        raise AirflowFailException(f"no layout could be split ({len(layouts)} read): {failed}")
    rows = replace_bronze_table(multiviewer.SOURCE, SEGMENTS_ENDPOINT, pa.concat_tables(tables).cast(SEGMENTS_SCHEMA))
    print(f"{len(tables)} of {len(layouts)} layouts split, {rows} segments written")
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
