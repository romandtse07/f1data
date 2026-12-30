"""
## Formula1.com race reports

Saves each Grand Prix's race report from Formula1.com, the article page as sent, one object per race:

    formula1/race_reports/year=<season>/<race>.html

Each object keeps the article's URL, title and publish time as metadata. A report already in the lake
is **never fetched again**, so what's read from it doesn't change with the site; delete the object to
fetch it anew.

- `years`: seasons to look through (empty = this year's). From 2023 on is where Jolpica stops saying
  why a car retired.
- `max_races`: most race pages to open this run, in calendar order.
- A race with no report (not run yet, cancelled) is left for a later run.
- One request at a time, at f1data.formula1.client.RATE_LIMITS.

Runs by hand. Publishes formula1_race_reports when it saves one, which starts formula1_retirements.
"""

import tempfile
from datetime import UTC, datetime
from pathlib import Path

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowSkipException
from include.lineage import Api, Lake, declare, flow
from include.gcloud_lake import bucket_names, upload
from include.lake_assets import FORMULA1_RACE_REPORTS
from include.retries import retry_only_transient

from f1data import formula1
from f1data.formula1.client import get_page
from f1data.formula1.race_reports import (
    list_races,
    race_url,
    read_article,
    report_name,
    report_url,
    reports_prefix,
    season_url,
)

MAX_RACES = 30

# Where the saved pages land, for lineage: a FILE_FOLDERS container in OpenMetadata.
REPORTS = reports_prefix().strip("/")



@task(**declare(checks=[Lake(REPORTS)]))
def select_races(params=None):
    """Races with no report in the lake, at most max_races, in calendar order."""
    years = sorted({int(y) for y in params["years"] or [datetime.now(UTC).year]})
    have = set(bucket_names(reports_prefix()))
    todo = []
    for year in years:
        with retry_only_transient(f"formula1.com season {year}"):
            page = get_page(season_url(year))
            if page is None:
                raise ValueError(f"no season page for {year}")
            races = list_races(page, year)
        missing = [r for r in races if report_name(year, r) not in have]
        print(f"{year}: {len(races)} races, {len(missing)} without a report in the lake")
        todo += [{"year": year, "race": r} for r in missing]
    return todo[:params["max_races"]]


# One at a time: the client's pace is per process, and each task is its own.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=1, **declare(
    flow("download", [Api(formula1.SOURCE, formula1.REPORTS_FOLDER)], [Lake(REPORTS)])
))
def fetch_report(race):
    year, name = race["year"], race["race"]
    get_current_context()["label"] = f"{year} {name}"
    with retry_only_transient(f"formula1.com race report {year} {name}"):
        page = get_page(race_url(year, name))
        url = report_url(page) if page else None
        if url is None:
            print(f"{year} {name}: no race report")
            return None
        html = get_page(url)
        if html is None:
            raise ValueError(f"{url} is linked but not there")
        article = read_article(html)  # a page that isn't an article fails here, before it's saved for good
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / report_name(year, name)
        path.parent.mkdir(parents=True)
        path.write_text(html, encoding="utf-8", newline="")
        return upload(path, tmp, mime_type="text/html; charset=utf-8", metadata={
            "url": article.url, "title": article.title, "published": article.published.isoformat(),
        })


# all_done: announce what was saved even if some races failed.
@task(outlets=[FORMULA1_RACE_REPORTS], trigger_rule="all_done")
def publish_reports(uploads, outlet_events=None):
    saved = [u for u in uploads if u]
    if not saved:
        raise AirflowSkipException("no reports saved, nothing to publish")
    outlet_events[FORMULA1_RACE_REPORTS].extra = {"files": saved}
    return saved


@task
def all_reports_fetched(uploads):
    """Upstream-fails when any race did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="formula1_race_reports",
    schedule=None,
    default_args={"retries": 2},
    tags=["f1", "formula1"],
    max_active_runs=1,
    params={
        "years": Param(None, type=["array", "null"], examples=[[2023, 2024]],
                       description="Seasons to look through, e.g. [2024] (empty = this year's)"),
        "max_races": Param(MAX_RACES, type="integer", minimum=1, maximum=200,
                           description="Most races to open this run, in calendar order"),
    },
)
def formula1_race_reports():
    uploads = fetch_report.expand(race=select_races())
    publish_reports(uploads)
    all_reports_fetched(uploads)


formula1_race_reports()
