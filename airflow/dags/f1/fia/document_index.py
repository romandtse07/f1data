"""
## FIA document index

Lists the season documents already in the lake (fia/documents/, from fia_documents_download)
with the metadata that DAG keeps on each PDF, and classifies each from its title
(f1data.fia.document_index): document number, kind, category, cars, session, offence.
One file per season:

    fia/document_index/year=<season>/part-0.parquet

bronze.fia__document_index reads them in place; f1_bigquery_external_tables makes it.

Reads the bucket listing only: **no request to fia.com**, and no PDF is opened.

- A season's file is rewritten only when its rows changed: a new document, or a change to the
  classifier (a fingerprint of the rows is kept on the file as metadata).
- `years` narrows it to some seasons.

Runs when fia_documents_download uploads a PDF (fia_documents), and by hand. Publishes
fia_lake_document_index when it writes files.
"""

import hashlib
import json

from airflow.sdk import Param, dag, task

from f1data import fia
from f1data.fia.document_index import index_lake_name, index_rows, to_table
from f1data.fia.documents import lake_prefix
from f1data.lake import lake_table
from include.lineage import Lake, declare, flow

# Lineage names: the season PDFs and their index.
DOCUMENTS = lake_prefix().strip("/")
INDEX = lake_table(fia.SOURCE, fia.DOCUMENT_INDEX_ENDPOINT)
from include.gcloud_lake import bucket_metadata, lake_files_metadata, write_and_upload
from include.lake_assets import FIA_DOCUMENTS, FIA_LAKE_DOCUMENT_INDEX, publish_lake_update


@task(**declare(flow("index", [Lake(DOCUMENTS)], [Lake(INDEX)]), checks=[Lake(INDEX)], inlets=[FIA_DOCUMENTS]))
def write_index(params=None):
    years = {int(y) for y in params["years"] or []}
    # A PDF without its metadata fails the run, but only if its season is one asked for.
    by_season = index_rows(bucket_metadata(lake_prefix()).items(), years)
    written = lake_files_metadata(lake_table(fia.SOURCE, fia.DOCUMENT_INDEX_ENDPOINT))
    uploads = []
    for season, rows in sorted(by_season.items()):
        name = index_lake_name(season)
        fingerprint = _fingerprint(rows)
        if written.get(name, {}).get("fingerprint") == fingerprint:
            print(f"{season}: {len(rows)} documents, unchanged")
            continue
        uploads.append(write_and_upload(to_table(rows), name, metadata={
            "fingerprint": fingerprint, "documents": str(len(rows)),
        }))
        print(f"{season}: {len(rows)} documents, written")
    return uploads


def _fingerprint(rows: list[dict]) -> str:
    """Changes when any of a season's rows does."""
    return hashlib.sha256(json.dumps(rows, default=str, sort_keys=True).encode()).hexdigest()


@task(outlets=[FIA_LAKE_DOCUMENT_INDEX])
def publish_lake_update_task(uploads, outlet_events=None):
    return publish_lake_update(FIA_LAKE_DOCUMENT_INDEX, [uploads], outlet_events)


@dag(
    doc_md=__doc__,
    dag_id="fia_document_index",
    schedule=FIA_DOCUMENTS,
    default_args={"retries": 1},
    tags=["f1", "fia"],
    max_active_runs=1,
    params={
        "years": Param(None, type=["array", "null"], examples=[[2026]],
                       description="Only these seasons, e.g. [2026] (empty = every season)")
    },
)
def fia_document_index():
    publish_lake_update_task(write_index())


fia_document_index()
