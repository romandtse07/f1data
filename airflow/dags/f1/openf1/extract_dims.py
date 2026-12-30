"""
## F1 Data Extract Example

Example that grabs a session, finds laps for that session, pushes to bucket.

Once every extract succeeds and at least one file was written, publishes the
openf1_lake_dims asset (listing the lake tables written) for downstream DAGs.
If meetings were written, also publishes openf1_lake_meetings, which starts
multiviewer_track_layout_extract; set `trigger_track_layout` off to skip that.
"""

from airflow.sdk import dag, task, Param, get_current_context
from airflow.sdk.exceptions import AirflowSkipException
from datetime import datetime

from f1data.openf1 import SOURCE
from f1data.openf1.extract import list_sessions, pull_dim, split_by_meeting, split_by_year
from f1data.lake import lake_name, lake_table
from include.lineage import Api, Lake, declare, flow
from include.lake_assets import OPENF1_LAKE_DIMS, OPENF1_LAKE_MEETINGS, publish_lake_update
from include.gcloud_lake import write_and_upload
from include.retries import retry_only_transient

current_year = datetime.now().year
YEAR_RANGE = list(range(2023, current_year + 1))

# Small enough that one unfiltered call returns the whole history (checked 2026-12-08).
ALL_AT_ONCE_DIMS = [
    "meetings", "sessions", "drivers", "session_result", "starting_grid",
    "championship_drivers", "championship_teams", "stints", "pit", "overtakes",
    "team_radio", "race_control", "weather",
]
# Unfiltered they get a "too much data" 422. Pull per meeting, not by date range:
# some rows have a null date and a date filter would drop them.
PER_MEETING_DIMS = ["laps", "position"]

@task
def get_meetings():
    with retry_only_transient("meetings"):
        return pull_dim("meetings")

@task(map_index_template="{{ endpoint_label }}", **declare(
    *(flow(e, [Api(SOURCE, e)], [Lake(lake_table(SOURCE, e))]) for e in ALL_AT_ONCE_DIMS)
))
def extract_all_at_once(endpoint, meetings):
    get_current_context()["endpoint_label"] = endpoint
    with retry_only_transient(endpoint):
        data = pull_dim(endpoint)
    if data is None:
        return []
    tables = split_by_year(endpoint, data, {meeting["meeting_key"]: meeting["year"] for meeting in meetings})
    return [write_and_upload(t, lake_name(SOURCE, endpoint, year)) for year, t in tables.items()]

@task(map_index_template="{{ label }}", **declare(
    *(flow(e, [Api(SOURCE, e)], [Lake(lake_table(SOURCE, e))]) for e in PER_MEETING_DIMS)
))
def extract_by_meeting(endpoint, meeting):
    key, year = meeting["meeting_key"], meeting["year"]
    get_current_context()["label"] = f"{endpoint} {key}"
    with retry_only_transient(f"{endpoint} meeting {key}"):
        data = pull_dim(endpoint, meeting_key=key)
    if data is None:
        return []
    tables = split_by_meeting(endpoint, data, {key: year})
    return [write_and_upload(t, lake_name(SOURCE, endpoint, y, meeting_key=mk)) for (y, mk), t in tables.items()]

@task(pool="default_pool")
def select_meetings(meetings, params=None):
    years = {int(y) for y in params["per_meeting_years"] or []}
    return [meeting for meeting in meetings or [] if meeting["year"] in years]

@task(pool="default_pool")
def select_allatonce_endpoints(params=None):
    return [endpoint for endpoint in params["endpoints"] or [] if endpoint in ALL_AT_ONCE_DIMS]

@task(pool="default_pool")
def select_meetings_endpoints(params=None):
    return[endpoint for endpoint in params["per_meeting_endpoints"] or [] if endpoint in PER_MEETING_DIMS]

@task(pool="default_pool", outlets=[OPENF1_LAKE_DIMS], trigger_rule="none_failed")
def publish_lake_update_task(allatonce_uploads, meeting_uploads, outlet_events=None):
    return publish_lake_update(OPENF1_LAKE_DIMS, [*allatonce_uploads, *meeting_uploads], outlet_events)

@task(pool="default_pool", outlets=[OPENF1_LAKE_MEETINGS])
def publish_meetings_update(tables, params=None):
    if lake_table(SOURCE, "meetings") not in tables:
        raise AirflowSkipException("no meetings files written")
    if not params["trigger_track_layout"]:
        raise AirflowSkipException("trigger_track_layout is off")

@dag(
    doc_md=__doc__,
    dag_id = 'f1_dim_extract',
    default_args={"pool": "openf1", "retries": 3},
    tags=["f1"],
    schedule=None,
    max_active_runs=1,
    params={
        "endpoints": Param(
            ALL_AT_ONCE_DIMS, 
            type=["array", "null"], 
            examples=ALL_AT_ONCE_DIMS
        ),
        "per_meeting_endpoints": Param(
            [],
            type=["array", "null"],
            examples=PER_MEETING_DIMS
        ),
        "per_meeting_years": Param(
            YEAR_RANGE, 
            type=["array", "null"], 
            examples=YEAR_RANGE
        ),
        "trigger_track_layout": Param(
            True,
            type="boolean",
            description="If meetings were written, start multiviewer_track_layout_extract for new meetings",
        ),
    }
)
def f1_dim_extract():
    meetings = get_meetings()
    selected_meetings = select_meetings(meetings)
    extracted_allatonce_files = extract_all_at_once.partial(meetings=meetings).expand(endpoint=select_allatonce_endpoints())
    extracted_meetings_files = extract_by_meeting.expand(endpoint=select_meetings_endpoints(), meeting=selected_meetings)
    published = publish_lake_update_task(extracted_allatonce_files, extracted_meetings_files)
    publish_meetings_update(published)

# Instantiate the Dag
f1_dim_extract()
