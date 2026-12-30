"""
## FIA stewards' decisions

Reads each stewards' decision PDF already in the lake (fia/documents/, from fia_documents_download)
with Gemini on Vertex AI, into one row of what it decided: outcome, penalties, parties, the
articles cited (f1data.fia.decisions). One Parquet file per PDF, written once:

    fia/decisions/year=<season>/<the PDF's name>.parquet

bronze.fia__decisions reads them in place; f1_bigquery_external_tables makes it.

Reads the bucket and calls Vertex AI: **no request to fia.com**. Each PDF is one billed Gemini call,
so a run only reads PDFs that have no file yet.

- The decisions are the documents f1data.fia.document_index classifies as one of
  f1data.fia.decisions.KINDS (infringements carry the penalties), worked out from the bucket
  listing the same way fia_document_index does.
- At most `max_files` a run, newest season first; `years` narrows it. It can't be more than Airflow's
  `max_map_length`, the most tasks one run can map; a backfill bigger than that takes more runs.
- `outdated` also reads again the PDFs whose file came from an older f1data.fia.decisions.VERSION
  (after a prompt or schema change).
- `documents` names PDFs to read whatever their state (lake object or file name); it overrides
  `years`, `outdated`, `failed` and `max_files`.
- Calls run in the `vertex` pool. A 429, a 5xx or a timeout retries the task. An answer that isn't a
  decision (blocked, cut off, not the schema) gets an empty file with metadata `status=failed` and
  the error, and fails its task without a retry; later runs skip it until `failed` is set (after a
  prompt change), so a PDF Gemini can't read isn't paid for again every run. A PDF that already has a
  decision keeps it if reading it again fails.
- A decision PDF that can't be placed in the lake (no year= folder, no metadata, two that would write
  the same file) is skipped with a log line; the others carry on.

Runs when fia_documents_download uploads a PDF (fia_documents), and by hand. Publishes
fia_lake_decisions when it writes files.
"""

from datetime import timedelta

from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Param, Variable, conf, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from google.auth.transport.requests import AuthorizedSession
from include.lineage import Lake, declare, flow
from include.gcloud_lake import (
    bucket_metadata,
    lake_files_metadata,
    read_object,
    write_and_upload,
)
from include.lake_assets import FIA_DOCUMENTS, FIA_LAKE_DECISIONS, publish_lake_update

from f1data import fia
from f1data.fia.decisions import (
    KINDS,
    SCHEMA,
    VERSION,
    extract,
    lake_name_of,
    to_row,
    to_table,
)
from f1data.fia.document_index import index_rows
from f1data.fia.documents import lake_prefix
from f1data.lake import lake_table
from f1data.web import is_transient

# Lineage names: the season PDFs and the decisions read from them.
DOCUMENTS = lake_prefix().strip("/")
DECISIONS = lake_table(fia.SOURCE, fia.DECISIONS_ENDPOINT)

MAX_FILES = 50
# One read_decision task is mapped per PDF, and Airflow fails a run that maps more than this.
MAX_MAPPED = conf.getint("core", "max_map_length")
FAILED = "failed"
# Characters of an error kept in the marker file's metadata.
_ERROR_CHARS = 500


@task(**declare(checks=[Lake(DOCUMENTS), Lake(DECISIONS)]))
def select_pdfs(params=None):
    """Decision PDFs to read this run, as lake object names: newest season first, at most max_files."""
    decisions = _decisions(params["years"] if not params["documents"] else None)
    if params["documents"]:
        return _named(params["documents"], decisions)
    done = _done()
    due = []
    for season, name in decisions:
        meta = done.get(lake_name_of(name))
        if meta is None:
            due.append((season, name))
        elif meta.get("status") == FAILED:
            if params["failed"]:
                due.append((season, name))
        elif params["outdated"] and int(meta.get("version") or 0) < VERSION:
            due.append((season, name))
    # File names start with the publish time (the folders above them name the event), so within a
    # season this is oldest first.
    todo = [name for _, name in sorted(due, key=lambda d: (-d[0], d[1].rsplit("/", 1)[-1]))][:params["max_files"]]
    print(f"{len(decisions)} decisions, {len(due)} due, reading {len(todo)} this run")
    return todo


def _done() -> dict[str, dict[str, str]]:
    """Metadata of every decision file in the lake, by its name."""
    return lake_files_metadata(lake_table(fia.SOURCE, fia.DECISIONS_ENDPOINT), file_glob="*.parquet")


def _decisions(years) -> list[tuple[int, str]]:
    """(season, lake object) of every decision PDF that can be placed in the lake.

    One object at a time, so an odd one (no metadata, no year= folder) is skipped, not the run;
    so are PDFs that would write the same file.
    """
    seasons = {int(y) for y in years or []}
    outputs: dict[str, list[tuple[int, str]]] = {}
    skipped = []
    for name, meta in bucket_metadata(lake_prefix()).items():
        try:
            rows = [(season, row["document"]) for season, found in index_rows([(name, meta)], seasons).items()
                    for row in found if row["kind"] in KINDS]
            for season, document in rows:
                outputs.setdefault(lake_name_of(document), []).append((season, document))
        except ValueError as e:
            skipped.append(str(e))
    clashes = {out: [d for _, d in found] for out, found in outputs.items() if len(found) > 1}
    skipped += [f"{names}: would all write {out}" for out, names in clashes.items()]
    if skipped:
        print(f"skipped {len(skipped)} PDF(s) that can't be placed in the lake:\n" + "\n".join(skipped))
    return [found[0] for out, found in outputs.items() if out not in clashes]


def _named(documents: list[str], decisions: list[tuple[int, str]]) -> list[str]:
    """The decision PDFs `documents` names, each by its lake object or file name."""
    by_name: dict[str, set[str]] = {}
    for _, name in decisions:
        for key in (name, name.rsplit("/", 1)[-1]):
            by_name.setdefault(key, set()).add(name)
    missing = [d for d in documents if d not in by_name]
    if missing:
        raise AirflowFailException(f"not decision PDFs in the lake: {missing}")
    ambiguous = {d: sorted(by_name[d]) for d in documents if len(by_name[d]) > 1}
    if ambiguous:
        raise AirflowFailException(f"in more than one season, give the object name: {ambiguous}")
    todo = list(dict.fromkeys(next(iter(by_name[d])) for d in documents))
    if len(todo) > MAX_MAPPED:
        raise AirflowFailException(f"{len(todo)} PDFs named, at most {MAX_MAPPED} a run (max_map_length)")
    print(f"reading {len(todo)} named PDF(s)")
    return todo


@task(map_index_template="{{ label }}", pool="vertex", **declare(
    flow("decisions", [Lake(DOCUMENTS)], [Lake(DECISIONS)]), inlets=[FIA_DOCUMENTS]
))
def read_decision(name):
    get_current_context()["label"] = name.rsplit("/", 1)[-1]
    pdf = read_object(name)
    session = AuthorizedSession(GCSHook().get_credentials())
    try:
        response = extract(session, pdf, project=Variable.get("gcp_project"))
        row = to_row(name, response)
        # Built here so data that doesn't fit the schema fails now, before a retry pays for the call again.
        table = to_table([row])
    except Exception as e:
        if is_transient(e):
            raise
        _mark_failed(name, e)
        raise AirflowFailException(f"{name}: {e!r}") from e
    print(f"{row['outcome']}: {len(row['penalties'])} penalties, {len(row['citations'])} citations "
          f"({row['model']}, {row['input_tokens']} in / {row['output_tokens']} out)")
    return [write_and_upload(table, lake_name_of(name), metadata={
        "document": name, "model": row["model"] or "", "version": str(VERSION),
    })]


def _mark_failed(name: str, error: Exception) -> None:
    """An empty file with the error, so later runs skip the PDF until `failed`; never over a decision."""
    out = lake_name_of(name)
    earlier = _done().get(out)
    if earlier is not None and earlier.get("status") != FAILED:
        print(f"read before, fails now; {out} left as it was")
        return
    write_and_upload(SCHEMA.empty_table(), out, metadata={
        "document": name, "status": FAILED, "version": str(VERSION), "error": repr(error)[:_ERROR_CHARS],
    })


# all_done: publish what did upload even if some PDFs failed.
@task(outlets=[FIA_LAKE_DECISIONS], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(FIA_LAKE_DECISIONS, uploads, outlet_events)


@task
def all_decisions_read(uploads):
    """Upstream-fails when any PDF did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="fia_decisions",
    schedule=FIA_DOCUMENTS,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=2)},
    tags=["f1", "fia"],
    max_active_runs=1,
    params={
        "max_files": Param(MAX_FILES, type="integer", minimum=1, maximum=MAX_MAPPED,
                           description="Most PDFs to read this run (newest seasons first); each is one Gemini call"),
        "years": Param(None, type=["array", "null"], examples=[[2026]],
                       description="Only these seasons, e.g. [2026] (empty = every season)"),
        "outdated": Param(False, type="boolean",
                          description="Also read again the PDFs read by an older version of the prompt or schema"),
        "failed": Param(False, type="boolean",
                        description="Also read again the PDFs Gemini couldn't read before (after a prompt change)"),
        "documents": Param(None, type=["array", "null"],
                           description="Only these decision PDFs, read again whatever their state: lake object or "
                                       "file names (overrides years, outdated, failed and max_files)"),
    },
)
def fia_decisions():
    uploads = read_decision.expand(name=select_pdfs())
    publish_lake_update_task(uploads)
    all_decisions_read(uploads)


fia_decisions()
