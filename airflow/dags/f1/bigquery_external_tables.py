"""
## BigQuery external tables

Makes sure each lake table (<source>/<endpoint>) has its external table,
bronze.<source>__<endpoint>, reading its Parquet files in place. Runs whenever an
extract DAG publishes a lake asset, and checks only the tables that run wrote files for.

Triggered by hand, it checks the `tables` given (e.g. "openf1/laps"), or every lake table.
Set `rebuild` to recreate the tables after a deliberate schema change.
"""

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from include.lineage import Bronze, Lake, declare, flow
from include.gcloud_external_tables import create_external_table
from include.lake_assets import (
    FIA_LAKE_DECISIONS,
    FIA_LAKE_DOCUMENT_INDEX,
    FIA_LAKE_REGULATION_PROVISIONS,
    FORMULA1_LAKE_RETIREMENTS,
    JOLPICA_LAKE_HISTORY,
    MULTIVIEWER_LAKE_TRACK_LAYOUT,
    OPENF1_LAKE_DIMS,
    OPENF1_LAKE_FACTS,
    TRACK_LAKE_CROSSINGS,
    TRACK_LAKE_DRAWN_LAYOUT,
    TRACK_LAKE_OUTLINE,
    TRACK_LAKE_PIT_LANE,
    tables_from_events,
)

from f1data.external_tables import LAKE_TABLES
from f1data.lake import split_lake_table


@task
def tables_to_check(params=None, triggering_asset_events=None):
    from_events = tables_from_events(triggering_asset_events)
    if from_events:
        return from_events
    requested = params["tables"] or list(LAKE_TABLES)
    unknown = [t for t in requested if t not in LAKE_TABLES]
    if unknown:
        raise AirflowFailException(f"unknown lake tables {unknown}; expected some of {list(LAKE_TABLES)}")
    return requested


@task(map_index_template="{{ label }}", **declare(
    *(flow(t, [Lake(t)], [Bronze(*split_lake_table(t))]) for t in LAKE_TABLES)
))
def ensure_external_table(table, params=None):
    get_current_context()["label"] = table
    return create_external_table(table, replace=params["rebuild"])


@dag(
    doc_md=__doc__,
    dag_id="f1_bigquery_external_tables",
    schedule=(OPENF1_LAKE_DIMS | OPENF1_LAKE_FACTS | MULTIVIEWER_LAKE_TRACK_LAYOUT | TRACK_LAKE_DRAWN_LAYOUT
              | TRACK_LAKE_CROSSINGS | TRACK_LAKE_OUTLINE | TRACK_LAKE_PIT_LANE
              | JOLPICA_LAKE_HISTORY | FIA_LAKE_REGULATION_PROVISIONS
              | FIA_LAKE_DOCUMENT_INDEX | FIA_LAKE_DECISIONS | FORMULA1_LAKE_RETIREMENTS),
    default_args={"retries": 2},
    tags=["f1", "bigquery"],
    max_active_runs=1,
    params={
        "tables": Param(None, type=["array", "null"], examples=list(LAKE_TABLES),
                        description="Manual runs: lake tables to check, e.g. openf1/laps (empty = all)"),
        "rebuild": Param(False, type="boolean",
                         description="Recreate the tables, re-reading their schema from the files"),
    },
)
def f1_bigquery_external_tables():
    ensure_external_table.expand(table=tables_to_check())


f1_bigquery_external_tables()
