"""
Getting lake files into GCS. f1data.lake decides the layout and how files are written;
this just writes them to a temp dir and uploads.
Right now I'm just impersonating the account, ended up not using default function
"""

import logging
import tempfile
from pathlib import Path

import pyarrow as pa
from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Variable

from f1data.lake import write_parquet

log = logging.getLogger(__name__)


def write_and_upload(table: pa.Table, name: str) -> str:
    """Write the table as Parquet in a temp dir, upload it as `name`, return its gs:// URI."""
    with tempfile.TemporaryDirectory() as tmp:
        uri = upload(write_parquet(table, Path(tmp) / name), tmp)
    log.info("uploaded %s rows to %s", f"{table.num_rows:,}", uri)
    return uri


def upload(path: Path, root: str) -> str:
    bucket = Variable.get("raw_bucket")
    name = path.relative_to(root).as_posix()
    GCSHook(impersonation_chain=Variable.get("airflow_sa")).upload(bucket, name, str(path))
    return f"gs://{bucket}/{name}"
