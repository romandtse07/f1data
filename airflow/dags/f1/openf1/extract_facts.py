"""
## F1 Fact Extract

Pulls telemetry (car_data, location, intervals) per session and writes one file per
endpoint and session: openf1/endpoint/year=YYYY/session_key=N/part-0.parquet.
Only sessions that have already ended are pulled.

Once every extract succeeds and at least one file was written, publishes the
openf1_lake_facts asset (listing the lake tables written) for downstream DAGs.
"""

from datetime import datetime, timedelta, timezone

from airflow.sdk import Param, dag, get_current_context, task

from f1data.openf1 import SOURCE
from f1data.openf1.extract import FCT_ENDPOINTS, list_sessions, pull_fct_session, session_year
from f1data.lake import lake_name, lake_table
from include.lineage import Api, Lake, declare, flow
from include.lake_assets import OPENF1_LAKE_FACTS, publish_lake_update
from include.gcloud_lake import write_and_upload
from include.retries import retry_only_transient

current_year = datetime.now().year
YEAR_RANGE = list(range(2023, current_year + 1))
# Only recorded during races (sprints included: their session_type is also "Race").
RACE_ONLY = {"intervals"}


@task
def get_sessions(params=None):
    years = [int(y) for y in params["years"] or []]
    keys = {int(k) for k in params["session_keys"] or []}
    now = datetime.now(timezone.utc)
    sessions = [s for y in years for s in list_sessions(y)]
    return [
        s for s in sessions
        if datetime.fromisoformat(s["date_end"]) < now
        and not s.get("is_cancelled")
        and (not keys or s["session_key"] in keys)
    ]


@task(pool="default_pool")
def select_endpoints(params=None):
    return [e for e in params["endpoints"] or [] if e in FCT_ENDPOINTS]


@task(map_index_template="{{ label }}", execution_timeout=timedelta(hours=1), **declare(
    *(flow(e, [Api(SOURCE, e)], [Lake(lake_table(SOURCE, e))]) for e in FCT_ENDPOINTS)
))
def extract_fact(session, endpoint):
    get_current_context()["label"] = (
        f"{endpoint} · {session_year(session)} {session['country_name']} · {session['session_name']}"
    )
    if endpoint in RACE_ONLY and session["session_type"] != "Race":
        return []
    with retry_only_transient(f"{endpoint} session {session['session_key']}"):
        table = pull_fct_session(endpoint, session)
    if table is None:
        return []
    name = lake_name(SOURCE, endpoint, session_year(session), session_key=session["session_key"])
    return [write_and_upload(table, name)]


@task(pool="default_pool", outlets=[OPENF1_LAKE_FACTS], trigger_rule="none_failed")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(OPENF1_LAKE_FACTS, uploads, outlet_events)


@dag(
    doc_md=__doc__,
    dag_id="f1_fact_extract",
    default_args={"pool": "openf1", "retries": 3},
    tags=["f1"],
    schedule=None,
    max_active_runs=1,
    params={
        "years": Param([current_year], type=["array", "null"], examples=YEAR_RANGE),
        "session_keys": Param(None, type=["array", "null"]),
        "endpoints": Param(list(FCT_ENDPOINTS), type=["array", "null"], examples=list(FCT_ENDPOINTS)),
    },
)
def f1_fact_extract():
    extracted = extract_fact.expand(session=get_sessions(), endpoint=select_endpoints())
    publish_lake_update_task(extracted)


f1_fact_extract()
