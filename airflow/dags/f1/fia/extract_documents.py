"""
## FIA season documents download

Source: fia.com, **not OpenF1**, so its rate limit doesn't apply.

Downloads the Formula One documents (stewards' decisions, summonses, notes...) shown on one
page that aren't in the lake yet, as-is, into the raw bucket:

    fia/documents/year=<season>/event=<event slug>/<published YYYY-MM-DDTHHMM>_<FIA file name>.pdf

The page is the season page (`season_url`, an F1 season page under fia.com/documents, never an event's page; the
season is read from it), or with `event` set, that event's page, as the page's "Event" filter
picks it: the season page is read first and the event's link taken from its dropdown, so a
name it doesn't list fails there, without a request for a page that may not exist. `published_from` and `published_to` keep only the documents published
in that window, both ends included, in the page's own Paris times: `2026-12-05` or
`2026-12-05 14:30`; a date alone as `published_to` takes in the whole day. Blank means no bound.

The publish time in the name is Europe/Paris wall-clock time, as the page shows it. The hour
that happens twice when the clocks go back in October is ambiguous in the name (accepted);
the `published` metadata carries the UTC offset, so it isn't.

The season page shows only the latest event's documents; any other event needs `event`.
A document counts as already there when an object with the same file name exists anywhere
under fia/documents/. Nothing is overwritten or deleted. Each object keeps the
FIA's title, URL, season, event and publish time as metadata.

Careful with fia.com: on 2026-12-14 a faster pull (one every 2 s) got the IP blocked,
browsing included. So:
- one request for the season page (two with `event`, unless it's the event the season page
  already shows: then the event's page, after the pace again), then one task per file, one at a time
- every task that requests fia.com, the season page included, waits the shared pace before
  its request (`fia_request_interval_s`, else client.REQUEST_INTERVAL_S) and runs in the `fia`
  pool (one slot) shared with the regulations DAG, so that pace is the gap between any two
  fia.com requests from either DAG
- at most `max_files` files a run (capped at MAX_FILES), newest first, after the time window
- no retries: the first file that fails for any reason fails, and every file after it
  skips without sending a request
- a refusal (anything but a 2xx, 404 or 410, or a page or file that isn't what was asked
  for; see f1data.fia.client), in either FIA DAG, is recorded in the Airflow Variable
  `fia_refused_at` (include/fia_refusals.py). While it's set, every fia.com task in both
  DAGs fails before it waits or requests, in this run and every later one. Clearing it is
  a manual step: once the block has lifted, delete the Variable (Admin > Variables, or
  `astro dev run variables delete fia_refused_at`), then run again; it skips whatever is
  already in the lake.

Scheduled runs happen only on the stack that sets the environment variable F1DATA_UNATTENDED
(the cloud VM; see airflow/README.md), on SCHEDULE. They take no event from their params: each
reads the next event of a walk through the seasons in include/fia_walk.SEASONS, and moves on once
the event has nothing left missing (include/fia_walk.py says how). Manual runs work as above,
wherever they run, and don't move the walk.

Each file uploaded publishes the fia_documents asset, which runs fia_document_index.
"""

import os
import tempfile
from pathlib import Path

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException
from include import fia_walk
from include.lineage import Api, Lake, declare, flow
from include.fia_refusals import fia_requests
from include.gcloud_lake import bucket_names, upload
from include.lake_assets import FIA_DOCUMENTS
from include.retries import retry_only_transient

from f1data.fia.client import MIME_TYPE
from f1data import fia
from f1data.fia.documents import (
    FOLDER,
    SEASON_URL,
    Document,
    download,
    find_event,
    lake_prefix,
    list_page,
    missing,
    page_of,
    paris_time,
    published_between,
)

# Where the PDFs land, for lineage: a FILE_FOLDERS container in OpenMetadata.
FILES = lake_prefix().strip("/")

MAX_FILES = 5
# How often the unattended stack starts a walk run (one at a time; MAX_FILES files a run at most).
# A run takes about a minute at the request pace, so fia.com gets a rest about as long between runs.
SCHEDULE = "*/2 * * * *"


@task(**declare(checks=[Lake(FILES)]))
def select_new(params=None):
    """Shown documents in the time window with no object of the same file name yet: newest first, at most max_files."""
    # The schema's bounds guard the form; this guards a run triggered with a conf that skips them.
    if not 1 <= params["max_files"] <= MAX_FILES:
        raise AirflowFailException(f"max_files must be 1 to {MAX_FILES}, got {params['max_files']!r}")
    max_files = params["max_files"]
    # Every param is checked before fia.com is asked anything; the event name, against the season page's dropdown.
    walking = get_current_context()["dag_run"].run_type == "scheduled"
    walk = fia_walk.read() if walking else None
    url = walk.season_url if walking else params["season_url"].strip()
    event = "" if walking else (params.get("event") or "").strip()
    if page_of(url)[1] is not None:
        # An event page is only ever reached through the season page's dropdown (see find_event).
        raise AirflowFailException(f"season_url {url!r} is an event's page; give the season page, and the event as event")
    start = paris_time(params["published_from"]) if (params.get("published_from") or "").strip() else None
    end = paris_time(params["published_to"], end=True) if (params.get("published_to") or "").strip() else None
    published_between([], start, end)
    # A recorded refusal fails this before the wait; fia_requests waits the pace and records a new refusal.
    with retry_only_transient("fia season page"), fia_requests():
        page = list_page(url)
    if walking:
        # The season page's dropdown, kept: page may be the event's next, and the walk goes by this list.
        season_events = page.events
        walk_event = fia_walk.event_to_read(season_events, walk)
        event = walk_event.name
    if event:
        event_page = find_event(page, event).url
        # The season page already holds its open event's documents: no second request for them.
        if not (page.documents and all(d.event == event for d in page.documents)):
            with retry_only_transient("fia event page"), fia_requests():
                page = list_page(event_page)
    shown = published_between(page.documents, start, end)
    new = missing(shown, bucket_names(lake_prefix()))
    todo = new[:max_files]
    if walking and len(new) <= max_files:
        # This run takes the rest of the event: the next one reads the next event.
        fia_walk.write(fia_walk.after(walk, season_events, walk_event))
    print(f"season {page.season}, event {event or '(season page)'}: {len(page.documents)} documents shown, "
          f"{len(shown)} published from {start or 'any time'} to {end or 'any time'}, "
          f"{len(shown) - len(new)} of them already in the lake, {len(new)} missing, fetching {len(todo)} this run")
    return [doc.to_dict() for doc in todo]


# One file per task, one task at a time.
@task(map_index_template="{{ label }}", max_active_tis_per_dag=1, **declare(
    flow("download", [Api(fia.SOURCE, FOLDER)], [Lake(FILES)]), outlets=[FIA_DOCUMENTS]
))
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

    with fia_requests(), tempfile.TemporaryDirectory() as tmp:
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
    schedule=SCHEDULE if os.environ.get("F1DATA_UNATTENDED") else None,
    catchup=False,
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
        "event": Param("", type="string",
                       description="An event of that season, spelled as the page's Event filter lists it "
                                   "(\"Abu Dhabi Grand Prix\"), to read its page; blank for the season page"),
        "published_from": Param("", type="string",
                                description="Earliest publish time to take, Paris time as the page shows it: "
                                            "2026-12-05 or 2026-12-05 14:30; blank for no bound"),
        "published_to": Param("", type="string",
                              description="Latest publish time to take, included, Paris time: 2026-12-07 "
                                          "(the whole day) or 2026-12-07 18:00; blank for no bound"),
    },
)
def fia_documents_download():
    fetch_file.expand(doc=select_new())


fia_documents_download()
