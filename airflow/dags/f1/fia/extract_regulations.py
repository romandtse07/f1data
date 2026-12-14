"""
## FIA regulations download

Source: fia.com, **not OpenF1**, so its rate limit doesn't apply.

Downloads every Formula One regulation PDF the FIA lists
(https://www.fia.com/regulation/category/110, the 2018 season on) that isn't in the lake
yet, as-is, into the raw bucket:

    fia_regulations/year=<season>/<published YYYY-MM-DD>_<FIA file name>.pdf

Every name starts with the listing's "Published on" date, since many FIA file names
carry no date. A document counts as already there when an object with the same file
name exists under any year, so the FIA moving it to another season doesn't fetch it again.
Nothing is overwritten or deleted: a re-published document gets a new name next to the
old one, and one the FIA withdraws stays in the lake. Each object keeps the FIA's title,
URL, season and publish date as metadata.

Careful with fia.com: on 2026-12-14 a faster pull (one every 2 s) got the IP blocked,
browsing included. So:
- one task per file, one at a time, each waiting 20 s before its request
- at most `max_files` files a run (newest seasons first)
- no retries: the first file that fails for any reason fails, and every file after it
  skips without sending a request. Leave fia.com alone until the block lifts, then run
  it again; it skips whatever is already in the lake.

PDFs only, so there's no lake asset or BigQuery table.
"""



import tempfile
import time
from pathlib import Path

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowSkipException
from include.gcloud_lake import bucket_names, upload
from include.retries import retry_only_transient

from f1data import fia
from f1data.fia.regulations import (
    MIME_TYPE,
    REQUEST_INTERVAL_S,
    Regulation,
    download,
    list_regulations,
)

MAX_FILES = 40


@task
def select_new(params=None):
    """Listed documents with no object of the same file name yet: newest season first, at most max_files."""
    with retry_only_transient("fia regulations list"):
        listed = list_regulations()
    have = {name.rsplit("/", 1)[-1] for name in bucket_names(f"{fia.SOURCE}/")}
    new = sorted((reg for reg in listed if reg.file_name not in have), key=lambda r: (-r.season, r.published))
    todo = new[:params["max_files"]]
    print(f"{len(listed)} listed, {len(listed) - len(new)} already in the lake, {len(new)} missing, "
          f"fetching {len(todo)} this run")
    return [reg.to_dict() for reg in todo]


# One file per task, one task at a time.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=1)
def fetch_file(doc):
    reg = Regulation.from_dict(doc)
    ti = get_current_context()["ti"]
    get_current_context()["label"] = f"{reg.season} {reg.file_name}"

    # Stop at the first failure: no file runs once another in this run has failed.
    failed = ti.get_ti_count(dag_id=ti.dag_id, task_ids=[ti.task_id], run_ids=[ti.run_id], states=["failed"])
    if failed:
        raise AirflowSkipException(f"{failed} file(s) already failed in this run; not touching fia.com")
    if reg.lake_name in bucket_names(reg.lake_name):
        raise AirflowSkipException(f"{reg.lake_name} is already in the lake")

    # Each task is a fresh process, so the pace is kept here, not by a limiter.
    time.sleep(REQUEST_INTERVAL_S)
    with tempfile.TemporaryDirectory() as tmp:
        path = download(reg, Path(tmp) / reg.lake_name)
        # One object per document, written whole: a file in the bucket is a complete one.
        uri = upload(path, tmp, mime_type=MIME_TYPE, metadata={
            "title": reg.title,
            "source_url": reg.url,
            "season": str(reg.season),
            "published": reg.published.isoformat(),
        })
    print(f"uploaded {uri}")
    return uri


@dag(
    doc_md=__doc__,
    dag_id="fia_regulations_download",
    schedule=None,
    # No retries anywhere: a failure stops the run (see fetch_file).
    default_args={"retries": 0},
    tags=["f1", "fia"],
    max_active_runs=1,
    params={
        "max_files": Param(MAX_FILES, type="integer", minimum=1,
                           description="Most PDFs to download this run (newest seasons first)"),
    },
)
def fia_regulations_download():
    fetch_file.expand(doc=select_new())


fia_regulations_download()
