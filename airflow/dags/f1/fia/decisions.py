"""
## FIA stewards' decisions

Reads each stewards' decision PDF already in the lake (fia/documents/, from fia_documents_download)
with Gemini on Vertex AI, into one row of what it decided: outcome, penalties, parties, the
articles cited (f1data.fia.decisions). One Parquet file per PDF, written once:

    fia/decisions/year=<season>/<the PDF's name>.parquet

bronze_fia.decisions reads them in place; f1_bigquery_external_tables makes it.

Reads the bucket and calls Vertex AI: **no request to fia.com**. Each PDF is one billed Gemini call,
so a run only reads PDFs that have no file yet.

- The decisions are the documents f1data.fia.document_index classifies as kind `decision`,
  worked out from the bucket listing the same way fia_document_index does.
- At most `max_files` a run, newest season first; `years` narrows it.
- `outdated` also reads again the PDFs whose file came from an older f1data.fia.decisions.VERSION
  (after a prompt or schema change).
- `documents` names PDFs to read whatever their state (lake object or file name); it overrides
  `years`, `outdated` and `max_files`.
- Calls run in the `vertex` pool. A 429, a 5xx or a timeout retries the task; an answer that isn't a
  decision (blocked, cut off) fails it without a retry, and the next run tries again.

Runs when fia_documents_download uploads a PDF (fia_documents), and by hand. Publishes
fia_lake_decisions when it writes files.
"""

from datetime import timedelta

from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Param, Variable, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from google.auth.transport.requests import AuthorizedSession
from include.gcloud_lake import bucket_metadata, lake_files_metadata, write_and_upload
from include.lake_assets import FIA_DOCUMENTS, FIA_LAKE_DECISIONS, publish_lake_update
from include.retries import retry_only_transient

from f1data import fia
from f1data.fia.decisions import VERSION, extract, lake_name_of, to_row, to_table
from f1data.fia.document_index import index_rows
from f1data.fia.documents import lake_prefix
from f1data.lake import lake_table

MAX_FILES = 50


@task
def select_pdfs(params=None):
    """Decision PDFs to read this run, as lake object names: newest season first, at most max_files."""
    decisions = _decisions(params["years"] if not params["documents"] else None)
    if params["documents"]:
        return _named(params["documents"], decisions)
    done = lake_files_metadata(lake_table(fia.SOURCE, fia.DECISIONS_ENDPOINT), file_glob="*.parquet")
    due = []
    for season, name in decisions:
        meta = done.get(lake_name_of(name))
        if meta is None or (params["outdated"] and int(meta.get("version") or 0) < VERSION):
            due.append((season, name))
    # File names start with the publish time (the folders above them name the event), so within a
    # season this is oldest first.
    todo = [name for _, name in sorted(due, key=lambda d: (-d[0], d[1].rsplit("/", 1)[-1]))][:params["max_files"]]
    print(f"{len(decisions)} decisions, {len(due)} due, reading {len(todo)} this run")
    return todo


def _decisions(years) -> list[tuple[int, str]]:
    """(season, lake object) of every decision PDF; fails if two would write the same file."""
    by_season = index_rows(bucket_metadata(lake_prefix()).items(), {int(y) for y in years or []})
    found = [(season, row["document"]) for season, rows in by_season.items() for row in rows
             if row["kind"] == "decision"]
    outputs: dict[str, list[str]] = {}
    for _, name in found:
        outputs.setdefault(lake_name_of(name), []).append(name)
    clashes = {out: names for out, names in outputs.items() if len(names) > 1}
    if clashes:
        raise AirflowFailException(f"decision PDFs that would write the same file: {clashes}")
    return found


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
    print(f"reading {len(todo)} named PDF(s)")
    return todo


@task(map_index_template="{{ label }}", pool="vertex", inlets=[FIA_DOCUMENTS])
def read_decision(name):
    get_current_context()["label"] = name.rsplit("/", 1)[-1]
    hook = GCSHook()
    pdf = hook.download(Variable.get("raw_bucket"), name)
    session = AuthorizedSession(hook.get_credentials())
    with retry_only_transient(name):
        response = extract(session, pdf, project=Variable.get("gcp_project"))
        row = to_row(name, response)
    print(f"{row['outcome']}: {len(row['penalties'])} penalties, {len(row['citations'])} citations "
          f"({row['model']}, {row['input_tokens']} in / {row['output_tokens']} out)")
    return [write_and_upload(to_table([row]), lake_name_of(name), metadata={
        "document": name, "model": row["model"] or "", "version": str(VERSION),
    })]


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
        "max_files": Param(MAX_FILES, type="integer", minimum=1,
                           description="Most PDFs to read this run (newest seasons first); each is one Gemini call"),
        "years": Param(None, type=["array", "null"], examples=[[2026]],
                       description="Only these seasons, e.g. [2026] (empty = every season)"),
        "outdated": Param(False, type="boolean",
                          description="Also read again the PDFs read by an older version of the prompt or schema"),
        "documents": Param(None, type=["array", "null"],
                           description="Only these decision PDFs, read again whatever their state: lake object or "
                                       "file names (overrides years, outdated and max_files)"),
    },
)
def fia_decisions():
    uploads = read_decision.expand(name=select_pdfs())
    publish_lake_update_task(uploads)
    all_decisions_read(uploads)


fia_decisions()
