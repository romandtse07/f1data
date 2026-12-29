"""
Getting lake files into GCS. f1data.lake decides the layout and how files are written;
this just writes them to a temp dir and uploads.
Each call reports the lake table it reads or writes as the task's lineage (include.lineage).
Objects move through the hook's storage client, not GCSHook.upload/download: those report every
object and temp file as lineage too, and the collector would keep each one (and its hook) for the
whole task. By default GCSHook adds nothing over the client's own retry and timeout.
The hooks use the google_cloud_default connection: who they act as is the environment's to say
(airflow/README.md), never the code's.
"""

import logging
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Variable
from google.cloud.storage import Bucket
from include.lineage import report_input, report_output

from f1data.lake import FILE_NAME, write_parquet
from f1data.lineage import lake_dataset

log = logging.getLogger(__name__)

# What GCSHook.upload sends a file as when no type is given.
_DEFAULT_MIME_TYPE = "application/octet-stream"


def _bucket(name: str) -> Bucket:
    return GCSHook().get_conn().bucket(name)


def write_and_upload(table: pa.Table, name: str, *, metadata: dict[str, str] | None = None) -> str:
    """Write the table as Parquet in a temp dir, upload it as `name`, return its gs:// URI."""
    with tempfile.TemporaryDirectory() as tmp:
        uri = upload(write_parquet(table, Path(tmp) / name), tmp, metadata=metadata)
    log.info("uploaded %s rows to %s", f"{table.num_rows:,}", uri)
    return uri


def upload(path: Path, root: str, *, mime_type: str | None = None, metadata: dict[str, str] | None = None) -> str:
    """Upload `path` as its path under `root` (e.g. "openf1/laps/year=2024/part-0.parquet"); return its gs:// URI."""
    bucket = Variable.get("raw_bucket")
    name = path.relative_to(root).as_posix()
    blob = _bucket(bucket).blob(name)
    if metadata:
        blob.metadata = metadata
    blob.upload_from_filename(str(path), content_type=mime_type or _DEFAULT_MIME_TYPE)
    report_output(lake_dataset, bucket, name)
    return f"gs://{bucket}/{name}"


def bucket_names(prefix: str) -> list[str]:
    """Names (no gs:// prefix) of every object under `prefix` in the raw bucket, e.g. "fia/regulations/"."""
    storage = GCSHook().get_conn()
    bucket = Variable.get("raw_bucket")
    names = [b.name for b in storage.list_blobs(bucket, prefix=prefix)]
    report_input(lake_dataset, bucket, prefix)
    return names


def bucket_metadata(prefix: str) -> dict[str, dict[str, str]]:
    """Like bucket_names, with each object's custom metadata (empty if none)."""
    storage = GCSHook().get_conn()
    bucket = Variable.get("raw_bucket")
    found = {b.name: b.metadata or {} for b in storage.list_blobs(bucket, prefix=prefix)}
    report_input(lake_dataset, bucket, prefix)
    return found


def lake_files(table: str) -> list[str]:
    """Names (lake_name paths, no gs:// prefix) of every part file a lake table ("openf1/laps") has in the bucket.

    Only files under a year= folder count, as lake_name writes them; strays elsewhere are ignored.
    """
    return list(lake_files_metadata(table))


def lake_files_metadata(table: str, *, file_glob: str = FILE_NAME) -> dict[str, dict[str, str]]:
    """Like lake_files, with each file's custom metadata (empty if none).

    file_glob matches the file names: a table whose files are named per source document
    (lake_name's file_name) passes "*.parquet".
    """
    storage = GCSHook().get_conn()
    bucket = Variable.get("raw_bucket")
    blobs = storage.list_blobs(bucket, prefix=f"{table}/", match_glob=f"{table}/year=*/**/{file_glob}")
    found = {b.name: b.metadata or {} for b in blobs}
    report_input(lake_dataset, bucket, table)
    return found


def download(name: str, path: Path) -> Path:
    """Save the raw bucket's object `name` (no gs:// prefix) at `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    bucket = Variable.get("raw_bucket")
    _bucket(bucket).blob(name).download_to_filename(str(path))
    report_input(lake_dataset, bucket, name)
    return path


def read_object(name: str) -> bytes:
    """The raw bucket's object `name` (no gs:// prefix), as bytes, e.g. a PDF under fia/documents/."""
    bucket = Variable.get("raw_bucket")
    data = _bucket(bucket).blob(name).download_as_bytes()
    report_input(lake_dataset, bucket, name)
    return data


def read_lake_file(name: str, columns: list[str] | None = None) -> pa.Table:
    """A lake file (lake_name path, no gs:// prefix) from the raw bucket, as a table of these columns."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / FILE_NAME
        bucket = Variable.get("raw_bucket")
        _bucket(bucket).blob(name).download_to_filename(str(path))
        report_input(lake_dataset, bucket, name)
        return pq.read_table(path, columns=columns)
