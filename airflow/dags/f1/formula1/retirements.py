"""
## Why cars retired, from the race reports

Reads each Formula1.com race report already in the lake (formula1/race_reports/, from
formula1_race_reports) with Gemini on Vertex AI: who didn't finish, why, how firmly the report says so
and the sentence it rests on (f1data.formula1.retirements). One Parquet file per report, written once:

    formula1/retirements/year=<season>/<race>.parquet

bronze.formula1__retirements reads them in place; f1_bigquery_external_tables makes it.

Reads the bucket and calls Vertex AI: no request to formula1.com. Each report is one billed Gemini call,
so a run only reads reports that have no file yet.

- `years` narrows it; `outdated` also reads again the reports read by an older
  f1data.formula1.retirements.VERSION (after a prompt or schema change).
- Calls run in the `vertex` pool. A 429, a 5xx or a timeout retries the task; an unusable answer fails it
  without a retry, and a later run tries that report again.

Runs when formula1_race_reports saves a report, and by hand. Publishes formula1_lake_retirements.
"""

from datetime import timedelta

from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Param, Variable, dag, get_current_context, task
from google.auth.transport.requests import AuthorizedSession
from include.lineage import Lake, declare, flow
from include.gcloud_lake import (
    bucket_names,
    lake_files_metadata,
    read_object,
    write_and_upload,
)
from include.lake_assets import (
    FORMULA1_LAKE_RETIREMENTS,
    FORMULA1_RACE_REPORTS,
    publish_lake_update,
)
from include.retries import retry_only_transient

from f1data import formula1
from f1data.formula1.race_reports import read_article, reports_prefix, split_report_name
from f1data.formula1.retirements import (
    VERSION,
    extract,
    lake_name_of,
    to_rows,
    to_table,
)
from f1data.lake import lake_table

# Lineage names: the saved pages and the retirements read from them.
REPORTS = reports_prefix().strip("/")
RETIREMENTS = lake_table(formula1.SOURCE, formula1.RETIREMENTS_ENDPOINT)



@task(**declare(checks=[Lake(REPORTS), Lake(RETIREMENTS)]))
def select_reports(params=None):
    """Saved reports to read this run, as lake object names, oldest season first."""
    years = {int(y) for y in params["years"] or []}
    reports = [n for n in bucket_names(reports_prefix()) if not years or split_report_name(n)[0] in years]
    done = lake_files_metadata(lake_table(formula1.SOURCE, formula1.RETIREMENTS_ENDPOINT), file_glob="*.parquet")
    todo = []
    for report in sorted(reports):
        meta = done.get(lake_name_of(report))
        if meta is None or (params["outdated"] and int(meta.get("version") or 0) < VERSION):
            todo.append(report)
    print(f"{len(reports)} reports, reading {len(todo)}")
    return todo


@task(map_index_template="{{ label }}", pool="vertex", **declare(
    flow("retirements", [Lake(REPORTS)], [Lake(RETIREMENTS)]), inlets=[FORMULA1_RACE_REPORTS]
))
def read_report(report):
    get_current_context()["label"] = " ".join(map(str, split_report_name(report)))
    # Outside the with: it takes a storage or credentials error for one no retry can fix.
    page = read_object(report).decode("utf-8")
    session = AuthorizedSession(GCSHook().get_credentials())
    project = Variable.get("gcp_project")
    with retry_only_transient(report):
        article = read_article(page)
        rows = to_rows(report, article, extract(session, article, project=project))
        table = to_table(rows)
    for r in rows:
        print(f"{r['driver']}: {r['category']} ({r['certainty']}), {r['cause']}"
              + ("" if r["quote_in_report"] else "  [quote not in the report]"))
    return [write_and_upload(table, lake_name_of(report), metadata={"report": report, "version": str(VERSION)})]


# all_done: publish what did upload even if some reports failed.
@task(outlets=[FORMULA1_LAKE_RETIREMENTS], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(FORMULA1_LAKE_RETIREMENTS, uploads, outlet_events)


@task
def all_reports_read(uploads):
    """Upstream-fails when any report did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="formula1_retirements",
    schedule=FORMULA1_RACE_REPORTS,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=2)},
    tags=["f1", "formula1"],
    max_active_runs=1,
    params={
        "years": Param(None, type=["array", "null"], examples=[[2024]],
                       description="Only these seasons (empty = every season saved)"),
        "outdated": Param(False, type="boolean",
                          description="Also read again the reports read by an older version of the prompt or schema"),
    },
)
def formula1_retirements():
    uploads = read_report.expand(report=select_reports())
    publish_lake_update_task(uploads)
    all_reports_read(uploads)


formula1_retirements()
