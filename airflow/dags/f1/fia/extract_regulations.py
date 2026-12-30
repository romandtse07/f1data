"""
## FIA regulations download

Source: fia.com, **not OpenF1**, so its rate limit doesn't apply.

Downloads every Formula One regulation PDF the FIA lists
(https://www.fia.com/regulation/category/110, the 2018 season on) that isn't in the lake
yet, as-is, into the raw bucket:

    fia/regulations/year=<season>/<published YYYY-MM-DD>_<FIA file name>.pdf

Every name starts with the listing's "Published on" date, since many FIA file names
carry no date. A document counts as already there when an object with the same file
name exists under any year, so the FIA moving it to another season doesn't fetch it again.
Nothing is overwritten or deleted: a re-published document gets a new name next to the
old one, and one the FIA withdraws stays in the lake. Each object keeps the FIA's title,
URL, season and publish date as metadata.

Careful with fia.com: on 2026-12-14 a faster pull (one every 2 s) got the IP blocked,
browsing included. So:
- one request for the listing, then one task per file, one at a time
- every task that requests fia.com, the listing included, waits the shared pace before
  its request (`fia_request_interval_s`, else client.REQUEST_INTERVAL_S) and runs in the `fia`
  pool (one slot) shared with the season documents DAG, so that pace is the gap between any two
  fia.com requests from either DAG
- at most `max_files` files a run (newest seasons first); `years` limits it to some seasons,
  `files` to particular documents
- no retries: the first file that fails for any reason fails, and every file after it
  skips without sending a request
- a refusal (anything but a 2xx, 404 or 410, or a page or file that isn't what was asked
  for; see f1data.fia.client), in either FIA DAG, is recorded in the Airflow Variable
  `fia_refused_at` (include/fia_refusals.py). While it's set, every fia.com task in both
  DAGs fails before it waits or requests, in this run and every later one. Clearing it is
  a manual step: once the block has lifted, delete the Variable (Admin > Variables, or
  `astro dev run variables delete fia_refused_at`), then run again; it skips whatever is
  already in the lake.

Each file uploaded publishes the fia_regulations asset, which runs fia_regulation_provisions.
"""

import tempfile
from pathlib import Path

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException
from include.lineage import Api, Lake, declare, flow
from include.fia_refusals import fia_requests
from include.gcloud_lake import bucket_names, upload
from include.lake_assets import FIA_REGULATIONS
from include.retries import retry_only_transient

from f1data import fia
from f1data.fia.regulations import (
    FOLDER,
    MIME_TYPE,
    Regulation,
    download,
    lake_prefix,
    list_regulations,
    missing,
)

# Where the PDFs land, for lineage: a FILE_FOLDERS container in OpenMetadata.
FILES = lake_prefix().strip("/")

MAX_FILES = 40


@task(**declare(checks=[Lake(FILES)]))
def select_new(params=None):
    """Listed documents with no object of the same file name yet: newest season first, at most max_files.

    `years` narrows it to those seasons (the season the FIA files a document under), and
    `files` to those documents: each a URL, the FIA's file name, or the file name in the lake.
    """
    # A recorded refusal fails this before the wait; fia_requests waits the pace and records a new refusal.
    with retry_only_transient("fia regulations list"), fia_requests():
        listed = list_regulations()
    years = sorted({int(y) for y in params["years"] or []})
    if years:
        unknown = set(years) - {reg.season for reg in listed}
        if unknown:
            raise AirflowFailException(f"seasons fia.com doesn't list: {sorted(unknown)}")
        listed = [reg for reg in listed if reg.season in set(years)]
        print(f"only seasons {years}")
    files = [f for f in params["files"] or [] if f.strip()]
    if files:
        unmatched = [f for f in files if not any(reg.matches(f) for reg in listed)]
        if unmatched:
            raise AirflowFailException(f"not in the listing{' for those seasons' if years else ''}: {unmatched}")
        listed = [reg for reg in listed if any(reg.matches(f) for f in files)]
        print(f"only {len(listed)} named file(s)")
    new = sorted(missing(listed, bucket_names(lake_prefix())), key=lambda r: (-r.season, r.published))
    todo = new[:params["max_files"]]
    print(f"{len(listed)} listed, {len(listed) - len(new)} already in the lake, {len(new)} missing, "
          f"fetching {len(todo)} this run")
    return [reg.to_dict() for reg in todo]


# One file per task, one task at a time.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=1, **declare(
    flow("download", [Api(fia.SOURCE, FOLDER)], [Lake(FILES)]), outlets=[FIA_REGULATIONS]
))
def fetch_file(doc):
    reg = Regulation.from_dict(doc)
    ti = get_current_context()["ti"]
    get_current_context()["label"] = f"{reg.season} {reg.file_name}"

    # Stop at the first failure: no file runs once another in this run has failed.
    failed = ti.get_ti_count(dag_id=ti.dag_id, task_ids=[ti.task_id], run_ids=[ti.run_id], states=["failed"])
    if failed:
        raise AirflowSkipException(f"{failed} file(s) already failed in this run; not touching fia.com")
    if not missing([reg], bucket_names(lake_prefix())):
        raise AirflowSkipException(f"{reg.file_name} is already in the lake")

    with fia_requests(), tempfile.TemporaryDirectory() as tmp:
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
    # No retries anywhere: a failure stops the run (see fetch_file). The fia pool (one slot) keeps
    # this DAG and the season documents one from requesting fia.com at the same time.
    default_args={"retries": 0, "pool": "fia"},
    tags=["f1", "fia"],
    max_active_runs=1,
    params={
        "max_files": Param(MAX_FILES, type="integer", minimum=1,
                           description="Most PDFs to download this run (newest seasons first)"),
        "years": Param(None, type=["array", "null"], examples=[[2024]],
                       description="Only these seasons, e.g. [2024] (empty = every season)"),
        "files": Param(None, type=["array", "null"],
                       examples=[["fia_2026_f1_regulations_-_section_b_sporting_-_iss_09_-_2026-10-01.pdf"]],
                       description="Only these documents: URL, FIA file name or lake file name (empty = all)"),
    },
)
def fia_regulations_download():
    fetch_file.expand(doc=select_new())


fia_regulations_download()
