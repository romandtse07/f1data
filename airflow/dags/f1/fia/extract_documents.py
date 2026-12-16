"""
## FIA season documents download

Source: fia.com, **not OpenF1**, so its rate limit doesn't apply.

Downloads the Formula One documents (stewards' decisions, summonses, notes...) shown on one
season page (`season_url`, an F1 season page under fia.com/documents; the season is read from
it) that aren't in the lake yet, as-is, into the raw bucket:

    fia/documents/year=<season>/event=<event slug>/<published YYYY-MM-DDTHHMM>_<FIA file name>.pdf

The publish time in the name is Europe/Paris wall-clock time, as the page shows it. The hour
that happens twice when the clocks go back in October is ambiguous in the name (accepted);
the `published` metadata carries the UTC offset, so it isn't.

The season page shows only the latest event's documents; the other events' pages aren't
read yet. A document counts as already there when an object with the same file name exists
anywhere under fia/documents/. Nothing is overwritten or deleted. Each object keeps the
FIA's title, URL, season, event and publish time as metadata.

Careful with fia.com: on 2026-12-14 a faster pull (one every 2 s) got the IP blocked,
browsing included. So:
- one request for the season page, then one task per file, one at a time
- every task that requests fia.com, the season page included, waits DOWNLOAD_INTERVAL_S
  before its request, and runs in the `fia` pool (one slot) shared with the regulations DAG,
  whose tasks wait their own interval the same way. So two fia.com requests from either DAG
  are never closer together than the shorter of the two intervals.
- at most `max_files` files a run (capped at MAX_FILES), newest first
- no retries: the first file that fails for any reason fails, and every file after it
  skips without sending a request
- a refusal (anything but a 2xx, 404 or 410, or a page or file that isn't what was asked
  for; see f1data.fia.client), in either FIA DAG, is recorded in the Airflow Variable
  `fia_refused_at` (include/fia_refusals.py). While it's set, every fia.com task in both
  DAGs fails before it waits or requests, in this run and every later one. Clearing it is
  a manual step: once the block has lifted, delete the Variable (Admin > Variables, or
  `astro dev run variables delete fia_refused_at`), then run again; it skips whatever is
  already in the lake.

PDFs only, so there's no lake asset or BigQuery table.
"""

import tempfile
import time
from pathlib import Path

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowSkipException
from include.fia_refusals import fia_requests
from include.gcloud_lake import bucket_names, upload
from include.retries import retry_only_transient

from f1data.fia.client import MIME_TYPE
from f1data.fia.documents import (
    DOWNLOAD_INTERVAL_S,
    SEASON_URL,
    Document,
    download,
    lake_prefix,
    list_season,
    missing,
)

MAX_FILES = 5


@task
def select_new(params=None):
    """Shown documents with no object of the same file name yet: newest first, at most max_files."""
    # The schema's bounds guard the form; this guards a run triggered with a conf that skips them.
    if not 1 <= params["max_files"] <= MAX_FILES:
        raise ValueError(f"max_files must be 1 to {MAX_FILES}, got {params['max_files']!r}")
    max_files = params["max_files"]
    # A recorded refusal fails this before the wait; a new one gets recorded (include/fia_refusals.py).
    with retry_only_transient("fia season page"), fia_requests():
        # The pool's last task may have just requested fia.com; keep the pace from it.
        time.sleep(DOWNLOAD_INTERVAL_S)
        page = list_season(params["season_url"].strip())
    new = missing(page.documents, bucket_names(lake_prefix()))
    todo = new[:max_files]
    print(f"season {page.season}: {len(page.events)} events, {len(page.documents)} documents shown, "
          f"{len(page.documents) - len(new)} already in the lake, {len(new)} missing, fetching {len(todo)} this run")
    return [doc.to_dict() for doc in todo]


# One file per task, one task at a time.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=1)
def fetch_file(doc):
    d = Document.from_dict(doc)
    ti = get_current_context()["ti"]
    get_current_context()["label"] = d.file_name

    # Stop at the first failure: no file runs once another in this run has failed.
    failed = ti.get_ti_count(dag_id=ti.dag_id, task_ids=[ti.task_id], run_ids=[ti.run_id], states=["failed"])
    if failed:
        raise AirflowSkipException(f"{failed} file(s) already failed in this run; not touching fia.com")
    if not missing([d], bucket_names(lake_prefix())):
        raise AirflowSkipException(f"{d.file_name} is already in the lake")

    with fia_requests():
        # Each task is a fresh process, so the pace is kept here, not by a limiter.
        time.sleep(DOWNLOAD_INTERVAL_S)
        with tempfile.TemporaryDirectory() as tmp:
            path = download(d, Path(tmp) / d.lake_name)
            # One object per document, written whole: a file in the bucket is a complete one.
            uri = upload(path, tmp, mime_type=MIME_TYPE, metadata={
                "title": d.title,
                "source_url": d.url,
                "season": str(d.season),
                "event": d.event,
                "published": d.published.isoformat(),
            })
    print(f"uploaded {uri}")
    return uri


@dag(
    doc_md=__doc__,
    dag_id="fia_documents_download",
    schedule=None,
    # No retries anywhere: a failure stops the run (see fetch_file). The fia pool (one slot) keeps
    # this DAG and the regulations one from requesting fia.com at the same time.
    default_args={"retries": 0, "pool": "fia"},
    tags=["f1", "fia"],
    max_active_runs=1,
    params={
        "max_files": Param(MAX_FILES, type="integer", minimum=1, maximum=MAX_FILES,
                           description=f"Most PDFs to download this run (newest first, {MAX_FILES} at most)"),
        "season_url": Param(SEASON_URL, type="string",
                            description="The F1 season documents page on fia.com to read (its season is in the URL)"),
    },
)
def fia_documents_download():
    fetch_file.expand(doc=select_new())


fia_documents_download()
