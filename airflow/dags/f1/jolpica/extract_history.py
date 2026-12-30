"""
## Jolpica history extract

Source: Jolpica (api.jolpi.ca, the Ergast successor), **not OpenF1**. Its rate limit is
its own, so tasks stay out of the openf1 pool.

Pulls race history season by season, back to 1950, and writes one file per endpoint
per season: jolpica/<endpoint>/year=YYYY/part-0.parquet (bronze.jolpica__<endpoint>).
Endpoints: races, results, qualifying, sprint, driver_standings and constructor_standings
(final standings only).

By default it pulls every season with no races file yet, plus the latest
`REFRESH_RECENT` seasons, whose results may still be changing. To pull again:
- `years`: pull exactly these seasons, nothing else
- `refetch_all`: pull every season

Paced at one request every 8 s (~450/hour, under Jolpica's 500/hour), so a full
backfill takes about 2 hours and a default run a few minutes. Season tasks run one at
a time: the pace is per process, so parallel tasks, or a local run alongside this one,
would add up past the limit.

Publishes jolpica_lake_history when it writes files, so the BigQuery external tables get made.
"""

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from include.lineage import Api, Lake, declare, flow
from include.gcloud_lake import lake_files, write_and_upload
from include.lake_assets import JOLPICA_LAKE_HISTORY, publish_lake_update
from include.retries import retry_only_transient

from f1data import jolpica
from f1data.jolpica.history import ENDPOINTS, list_seasons, pull_season
from f1data.lake import lake_name, lake_table, partition_values

# Uploaded last in each season, so its file marks the season as pulled.
SEASON_MARKER = "races"
REFRESH_RECENT = 2


@task(**declare(checks=[Lake(lake_table(jolpica.SOURCE, SEASON_MARKER))]))
def select_seasons(params=None):
    with retry_only_transient("jolpica seasons"):
        seasons = list_seasons()
    forced = sorted({int(y) for y in params["years"] or []})
    unknown = set(forced) - set(seasons)
    if unknown:
        raise AirflowFailException(f"years Jolpica doesn't have: {sorted(unknown)}")
    if forced:
        print(f"pulling the {len(forced)} seasons asked for")
        return forced
    if params["refetch_all"]:
        print(f"pulling all {len(seasons)} seasons (refetch_all)")
        return seasons

    marker_files = lake_files(lake_table(jolpica.SOURCE, SEASON_MARKER))
    have = {partition_values(name)["year"] for name in marker_files}
    recent = set(seasons[-REFRESH_RECENT:])
    todo = [s for s in seasons if s not in have or s in recent]
    print(f"{len(seasons)} seasons, {len(have)} in the lake, {len(todo)} to pull "
          f"(incl. the latest {REFRESH_RECENT})")
    return todo


# One at a time: the request pace is per process (see the doc above).
@task(map_index_template="{{ label }}", max_active_tis_per_dag=1, **declare(
    *(flow(e, [Api(jolpica.SOURCE, e)], [Lake(lake_table(jolpica.SOURCE, e))]) for e in ENDPOINTS)
))
def extract_season(season):
    get_current_context()["label"] = str(season)
    with retry_only_transient(f"jolpica season {season}"):
        tables = pull_season(season)
    # Everything is fetched before anything is uploaded, and the marker goes last,
    # so a season with a races file has all its files.
    order = sorted(tables, key=lambda endpoint: endpoint == SEASON_MARKER)
    return [write_and_upload(tables[e], lake_name(jolpica.SOURCE, e, season)) for e in order]


# all_done: publish what did upload even if some seasons failed.
@task(outlets=[JOLPICA_LAKE_HISTORY], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(JOLPICA_LAKE_HISTORY, uploads, outlet_events)


@task
def all_seasons_fetched(uploads):
    """Upstream-fails when any season did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="jolpica_history_extract",
    schedule=None,
    default_args={"retries": 3},
    tags=["f1", "jolpica"],
    max_active_runs=1,
    params={
        "years": Param(None, type=["array", "null"], description="Pull exactly these seasons (empty = default scope)"),
        "refetch_all": Param(False, type="boolean", description="Pull every season"),
    },
)
def jolpica_history_extract():
    uploads = extract_season.expand(season=select_seasons())
    publish_lake_update_task(uploads)
    all_seasons_fetched(uploads)


jolpica_history_extract()
