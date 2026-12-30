"""
## MultiViewer track layout extract

Source: MultiViewer (api.multiviewer.app), **not OpenF1**. Its rate limit is its own,
so fetches stay out of the openf1 pool and run a few at a time.

Pulls each meeting's track layout (outline, corners, marshal sectors) from the
`circuit_info_url` on OpenF1's meetings, and writes one file per meeting:
multiviewer/track_layout/year=YYYY/meeting_key=N/part-0.parquet
(bronze.multiviewer__track_layout in BigQuery).

The meeting list is read from bronze.openf1__meetings in BigQuery, so OpenF1 isn't called.
By default only meetings with no layout file yet are pulled. To pull again:
- `meeting_keys`: re-pull just these meetings
- `refetch_all`: re-pull every meeting in scope

`years` limits the scope (empty = every year in bronze).

Runs after any f1_dim_extract run that wrote meetings (the openf1_lake_meetings asset;
that DAG's `trigger_track_layout` param turns this off), and by hand.

MultiViewer serves one reference layout per circuit, usually from an older season
(`layout_year` shows which), so a re-pull rarely changes anything. Circuits it doesn't
know yet get a 404 and no file, so each run tries them again; track_drawn_layout draws those
it can from telemetry meanwhile, into a table of its own.

Publishes multiviewer_lake_track_layout when it writes files, so the BigQuery external table gets made.
"""

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from include.lineage import Api, Bronze, Lake, declare, flow
from include.gcloud_bronze import bronze_column
from include.gcloud_lake import lake_files, write_and_upload
from include.lake_assets import (
    MULTIVIEWER_LAKE_TRACK_LAYOUT,
    OPENF1_LAKE_MEETINGS,
    publish_lake_update,
)
from include.retries import retry_only_transient

from f1data import multiviewer
from f1data.lake import lake_name, lake_table, partition_values
from f1data.multiviewer.track_layout import (
    LAYOUT_ENDPOINT,
    get_layout,
    layout_table,
    layout_url,
)
from f1data.openf1 import SOURCE as OPENF1
from f1data.openf1.extract import PAYLOAD_COLUMN, dim_records


@task(**declare(checks=[Bronze(OPENF1, "meetings"), Lake(lake_table(multiviewer.SOURCE, LAYOUT_ENDPOINT))]))
def select_meetings(params=None):
    meetings = dim_records(bronze_column(OPENF1, "meetings", PAYLOAD_COLUMN))
    years = {int(y) for y in params["years"] or []}
    forced = {int(k) for k in params["meeting_keys"] or []}

    unknown = forced - {m["meeting_key"] for m in meetings}
    if unknown:
        raise AirflowFailException(f"meeting_keys not in bronze meetings: {sorted(unknown)}")

    in_scope = [m for m in meetings if not years or m["year"] in years]
    # Only per-meeting files count; anything else under the endpoint can't say which meeting it covers.
    layout_files = lake_files(lake_table(multiviewer.SOURCE, LAYOUT_ENDPOINT))
    in_lake = {partition_values(name).get("meeting_key") for name in layout_files} - {None}
    have = set() if params["refetch_all"] else in_lake
    todo = [m for m in in_scope if m["meeting_key"] not in have or m["meeting_key"] in forced]
    # Forced keys count even outside `years`: naming a meeting is the stronger ask.
    todo += [m for m in meetings if m["meeting_key"] in forced and m not in todo]
    print(f"{len(in_scope)} meetings in scope, {len(in_lake)} layouts in the lake, {len(todo)} to pull"
          + (" (refetch_all)" if params["refetch_all"] else ""))
    return sorted(todo, key=lambda m: m["meeting_key"])


# A few at a time: MultiViewer is a free API, not ours to hammer.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=3, **declare(
    flow(LAYOUT_ENDPOINT, [Api(multiviewer.SOURCE, LAYOUT_ENDPOINT)], [Lake(lake_table(multiviewer.SOURCE, LAYOUT_ENDPOINT))])
))
def extract_layout(meeting):
    key, year = meeting["meeting_key"], meeting["year"]
    get_current_context()["label"] = f"{year} {meeting.get('meeting_name', key)}"
    with retry_only_transient(f"multiviewer track layout meeting {key}"):
        url = layout_url(meeting)
        if url is None:
            print(f"meeting {key}: no circuit_info_url, skipped")
            return []
        layout = get_layout(url)
        if layout is None:
            return []
        table = layout_table(meeting, layout)
    return [write_and_upload(table, lake_name(multiviewer.SOURCE, LAYOUT_ENDPOINT, year, meeting_key=key))]


# all_done: publish what did upload even if some meetings failed. Later runs skip those
# meetings (their files exist), so this is the only chance to announce them.
@task(outlets=[MULTIVIEWER_LAKE_TRACK_LAYOUT], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(MULTIVIEWER_LAKE_TRACK_LAYOUT, uploads, outlet_events)


@task
def all_layouts_fetched(uploads):
    """Upstream-fails when any meeting did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="multiviewer_track_layout_extract",
    schedule=OPENF1_LAKE_MEETINGS,
    default_args={"retries": 3},
    tags=["f1", "multiviewer"],
    max_active_runs=1,
    params={
        "years": Param(None, type=["array", "null"], description="Only meetings in these years (empty = all)"),
        "meeting_keys": Param(None, type=["array", "null"],
                              description="Re-pull these meetings even if their layout is already in the lake"),
        "refetch_all": Param(False, type="boolean", description="Re-pull every meeting in scope"),
    },
)
def multiviewer_track_layout_extract():
    uploads = extract_layout.expand(meeting=select_meetings())
    publish_lake_update_task(uploads)
    all_layouts_fetched(uploads)


multiviewer_track_layout_extract()
