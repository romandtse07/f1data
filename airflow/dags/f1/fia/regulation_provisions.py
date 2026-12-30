"""
## FIA regulation provisions

Reads the regulation PDFs already in the lake (fia/regulations/, from fia_regulations_download)
into one row per numbered provision, with the style the FIA gives meaning to (struck, pink, red,
orange, green) kept: f1data.fia.articles. One Parquet file per PDF, written once:

    fia/regulation_provisions/year=<season>/<the PDF's name>.parquet

bronze.fia__regulation_provisions reads them in place; f1_bigquery_external_tables makes it.

Reads the bucket only: **no request to fia.com**, so it's outside the `fia` pool and its pace.

- A PDF is done when its Parquet file exists, so a new issue never rewrites another's file.
- A PDF in no known layout (see f1data.fia.articles.LAYOUTS) gets an empty file with metadata
  `layout=unknown`, so it isn't downloaded again every run. `reparse`: "unknown" reads those again
  (after adding a layout), "failed" those that failed, "all" every PDF (after a parser change).
- A PDF in a known layout that fails to parse (f1data.fia.articles.ParseError: no cover date, no
  provisions found) gets an empty file with metadata `layout=failed` and the error, then fails its
  task without a retry; the others carry on, what was written is published, and the run ends
  failed. Later runs skip it until `reparse` "failed" (after fixing the parser). Other errors (a
  download, a bug) fail the task and leave no file, so the next run tries again.
- A reparse never replaces a PDF's provisions with an empty file: if it now fails or reads as
  unknown, its task fails and the earlier file stays.
- At most `max_files` a run, newest season first; `years` narrows it. A 100-page PDF takes
  about a minute (pdfminer reading it).
- `documents` names PDFs to read whatever their state (lake object name or just the file name);
  it overrides `years`, `reparse` and `max_files`. A name that isn't in the lake, or a file name in
  more than one season, fails the run.

Runs when fia_regulations_download uploads a PDF (fia_regulations), and by hand. Publishes
fia_lake_regulation_provisions when it writes files.
"""

import tempfile
from pathlib import Path

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException

from f1data import fia
from f1data.fia.articles import (
    ParseError,
    UnknownLayout,
    empty_table,
    lake_name_of,
    parse,
    to_table,
)
from f1data.fia.regulations import lake_prefix
from f1data.lake import lake_table, partition_values
from include.lineage import Lake, declare, flow

# Lineage names: the regulation PDFs and the provisions read from them.
REGULATIONS = lake_prefix().strip("/")
PROVISIONS = lake_table(fia.SOURCE, fia.PROVISIONS_ENDPOINT)
from include.gcloud_lake import (
    bucket_names,
    download,
    lake_files_metadata,
    write_and_upload,
)
from include.lake_assets import (
    FIA_LAKE_REGULATION_PROVISIONS,
    FIA_REGULATIONS,
    publish_lake_update,
)

MAX_FILES = 50
# PDFs parsed at once; each is one CPU-bound process.
PARALLEL = 4
UNKNOWN = "unknown"
FAILED = "failed"
# Characters of a parse error kept in the marker file's metadata.
_ERROR_CHARS = 500


@task(**declare(checks=[Lake(REGULATIONS), Lake(PROVISIONS)]))
def select_pdfs(params=None):
    """Regulation PDFs to read this run, as lake object names: newest season first, at most max_files."""
    if params["documents"]:
        return _named(params["documents"])
    done = lake_files_metadata(lake_table(fia.SOURCE, fia.PROVISIONS_ENDPOINT), file_glob="*.parquet")
    years = {int(y) for y in params["years"] or []}
    reparse = params["reparse"]
    due, odd = [], []
    for name in bucket_names(lake_prefix()):
        if not name.lower().endswith(".pdf"):
            continue
        try:
            out = lake_name_of(name)
        except ValueError:
            odd.append(name)
            continue
        season = partition_values(out)["year"]
        if years and season not in years:
            continue
        meta = done.get(out)
        if meta is None or reparse == "all" or (reparse in (UNKNOWN, FAILED) and meta.get("layout") == reparse):
            due.append((season, name))
    if odd:
        print(f"not under fia/regulations/year=YYYY/, skipped: {odd}")
    # Names start with the publish date, so within a season this is oldest first.
    todo = [name for _, name in sorted(due, key=lambda d: (-d[0], d[1]))[:params["max_files"]]]
    print(f"{len(due)} PDF(s) due (reparse={reparse}{f', seasons {sorted(years)}' if years else ''}), "
          f"reading {len(todo)} this run")
    return todo


def _named(documents: list[str]) -> list[str]:
    """The lake PDFs `documents` names, each by its object name or file name.

    Fails on a name not in the lake, and on a file name in more than one season.
    """
    by_name: dict[str, set[str]] = {}
    for name in bucket_names(lake_prefix()):
        try:
            lake_name_of(name)
        except ValueError:
            continue
        for key in (name, name.rsplit("/", 1)[-1]):
            by_name.setdefault(key, set()).add(name)
    missing = [d for d in documents if d not in by_name]
    if missing:
        raise AirflowFailException(f"not regulation PDFs in the lake: {missing}")
    ambiguous = {d: sorted(by_name[d]) for d in documents if len(by_name[d]) > 1}
    if ambiguous:
        raise AirflowFailException(f"in more than one season, give the object name: {ambiguous}")
    todo = list(dict.fromkeys(next(iter(by_name[d])) for d in documents))
    print(f"reading {len(todo)} named PDF(s)")
    return todo


@task(map_index_template="{{ label }}", max_active_tis_per_dag=PARALLEL, **declare(
    flow("provisions", [Lake(REGULATIONS)], [Lake(PROVISIONS)]), checks=[Lake(PROVISIONS)], inlets=[FIA_REGULATIONS]
))
def read_pdf(name):
    get_current_context()["label"] = name.rsplit("/", 1)[-1]
    with tempfile.TemporaryDirectory() as tmp:
        path = download(name, Path(tmp) / "regulation.pdf")
        try:
            rows = parse(path, document=name)
            table, layout = to_table(rows), rows[0]["layout"]
        except UnknownLayout as e:
            _keep_earlier_provisions(name, e)
            # Written empty, so the PDF counts as done until reparse=unknown.
            print(f"no known layout, writing an empty file: {e}")
            table, layout = empty_table(), UNKNOWN
        except ParseError as e:
            _keep_earlier_provisions(name, e)
            # The same PDF fails the same way every time: mark it so later runs skip it until
            # reparse=failed, and fail this task once, without a retry.
            write_and_upload(empty_table(), lake_name_of(name), metadata={
                "document": name, "layout": FAILED, "provisions": "0", "error": str(e)[:_ERROR_CHARS],
            })
            raise AirflowFailException(f"{name}: {e}") from e
    print(f"{layout}: {table.num_rows} provisions")
    return [write_and_upload(table, lake_name_of(name), metadata={
        "document": name, "layout": layout, "provisions": str(table.num_rows),
    })]


def _keep_earlier_provisions(name: str, error: Exception) -> None:
    """Fail without a retry, writing nothing, if the PDF already has provisions: a reparse got worse."""
    out = lake_name_of(name)
    earlier = lake_files_metadata(lake_table(fia.SOURCE, fia.PROVISIONS_ENDPOINT), file_glob="*.parquet").get(out)
    if earlier is not None and earlier.get("layout") not in (UNKNOWN, FAILED):
        raise AirflowFailException(
            f"{name}: read as {earlier.get('layout')} before, fails now ({error}); {out} left as it was"
        ) from error


# all_done: publish what did upload even if some PDFs failed.
@task(outlets=[FIA_LAKE_REGULATION_PROVISIONS], trigger_rule="all_done")
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(FIA_LAKE_REGULATION_PROVISIONS, uploads, outlet_events)


@task
def all_pdfs_read(uploads):
    """Upstream-fails when any PDF did, so the run still shows failed after publish succeeds."""


@dag(
    doc_md=__doc__,
    dag_id="fia_regulation_provisions",
    schedule=FIA_REGULATIONS,
    default_args={"retries": 1},
    tags=["f1", "fia"],
    max_active_runs=1,
    params={
        "max_files": Param(MAX_FILES, type="integer", minimum=1,
                           description="Most PDFs to read this run (newest seasons first)"),
        "years": Param(None, type=["array", "null"], examples=[[2026]],
                       description="Only these seasons, e.g. [2026] (empty = every season)"),
        "reparse": Param("none", enum=["none", UNKNOWN, FAILED, "all"],
                         description="Read again: none, PDFs of unknown layout, PDFs that failed to parse, or all PDFs"),
        "documents": Param(None, type=["array", "null"],
                           examples=[["2025-06-10_fia_2026_f1_regulations_-_section_d_financial_regulations_-_f1_teams_-_iss_03-_2025-06-10.pdf"]],
                           description="Only these PDFs, read again whatever their state: lake object or file names "
                                       "(overrides years, reparse and max_files)"),
    },
)
def fia_regulation_provisions():
    uploads = read_pdf.expand(name=select_pdfs())
    publish_lake_update_task(uploads)
    all_pdfs_read(uploads)


fia_regulation_provisions()
