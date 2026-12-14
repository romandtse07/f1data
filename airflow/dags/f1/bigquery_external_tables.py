"""
## BigQuery external tables

Makes sure each lake endpoint has its external table in the bronze dataset, reading
its Parquet files in place. Runs whenever an extract DAG publishes a lake asset, and
checks only the endpoints that run wrote files for.

Triggered by hand, it checks the `endpoints` given, or every endpoint in the lake.
Set `rebuild` to recreate the tables after a deliberate schema change.
"""

from airflow.sdk import Param, dag, get_current_context, task

from f1data.external_tables import LAKE_ENDPOINTS
from include.gcloud_external_tables import create_external_table
from include.lake_assets import MULTIVIEWER_LAKE_TRACK_LAYOUT, OPENF1_LAKE_DIMS, OPENF1_LAKE_FACTS, endpoints_from_events


@task
def endpoints_to_check(params=None, triggering_asset_events=None):
    from_events = endpoints_from_events(triggering_asset_events)
    if from_events:
        return from_events
    requested = params["endpoints"] or list(LAKE_ENDPOINTS)
    unknown = [e for e in requested if e not in LAKE_ENDPOINTS]
    if unknown:
        raise ValueError(f"unknown endpoints {unknown}; expected some of {list(LAKE_ENDPOINTS)}")
    return requested


@task(map_index_template="{{ label }}")
def ensure_external_table(endpoint, params=None):
    get_current_context()["label"] = endpoint
    return create_external_table(endpoint, replace=params["rebuild"])


@dag(
    doc_md=__doc__,
    dag_id="f1_bigquery_external_tables",
    schedule=OPENF1_LAKE_DIMS | OPENF1_LAKE_FACTS | MULTIVIEWER_LAKE_TRACK_LAYOUT,
    default_args={"retries": 2},
    tags=["f1", "bigquery"],
    max_active_runs=1,
    params={
        "endpoints": Param(None, type=["array", "null"], examples=list(LAKE_ENDPOINTS),
                           description="Manual runs: endpoints to check (empty = all)"),
        "rebuild": Param(False, type="boolean",
                         description="Recreate the tables, re-reading their schema from the files"),
    },
)
def f1_bigquery_external_tables():
    ensure_external_table.expand(endpoint=endpoints_to_check())


f1_bigquery_external_tables()
