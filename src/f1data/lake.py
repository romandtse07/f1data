"""Write f1data tables as lake files: object layout and Parquet encoding.

Every file sits under its source, then its endpoint:

    <source>/<endpoint>/year=YYYY[/meeting_key=N | /session_key=N]/part-0.parquet

A table whose rows come one source file at a time (a regulation PDF's provisions) can name
its own files instead (file_name), so each one is written once and never rewritten.

The source is the same name everywhere: the lake's root folder, the bronze tables' prefix
(bronze.<source>__<endpoint>, see f1data.external_tables) and the dbt source. A "lake table" is
the "<source>/<endpoint>" prefix, e.g. "openf1/laps": one BigQuery table each.

Writes to a local path only. Where that path lives (temp dir, bucket) is the caller's call:

    name = lake_name("openf1", "laps", 2024)
    write_parquet(table, Path(root) / name)
"""
import logging
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

log = logging.getLogger(__name__)

FILE_NAME = "part-0.parquet"
# Delta encoding roughly halves telemetry files; date alone is ~65% of them otherwise.
DELTA_COLUMNS = {"date", "x", "y", "z"}
_TS = pa.timestamp("us", tz="UTC")


def lake_name(
        source: str, endpoint: str, year: int, *, meeting_key: int | None = None, session_key: int | None = None,
        file_name: str = FILE_NAME,
    ) -> str:
    """source/endpoint/year=YYYY[/meeting_key=N | /session_key=N]/<file_name, by default part-0.parquet>.

    Fixed per key, so a re-run overwrites exactly the file it covers. Name at the
    grain you pulled: a file written from one meeting's rows must carry meeting_key,
    or it replaces the whole year.
    """
    if meeting_key is not None and session_key is not None:
        raise ValueError("pass meeting_key or session_key, not both")
    if not _is_file_name(file_name):
        raise ValueError(f"bad file name {file_name!r}: a .parquet name with no '/' or '='")
    for label, value in (("source", source), ("endpoint", endpoint)):
        if not value or "/" in value or "=" in value:
            raise ValueError(f"bad {label} {value!r}")
    parts = [source, endpoint, f"year={year}"]
    if meeting_key is not None:
        parts.append(f"meeting_key={meeting_key}")
    if session_key is not None:
        parts.append(f"session_key={session_key}")
    return "/".join([*parts, file_name])


def lake_table(source: str, endpoint: str) -> str:
    """The "<source>/<endpoint>" prefix every file of one table sits under."""
    return f"{source}/{endpoint}"


def split_lake_table(table: str) -> tuple[str, str]:
    """("openf1", "laps") from "openf1/laps"."""
    source, sep, endpoint = table.partition("/")
    if not sep or not source or not endpoint or "/" in endpoint:
        raise ValueError(f"not a <source>/<endpoint> lake table: {table!r}")
    return source, endpoint


def partition_keys(name: str) -> tuple[str, ...]:
    """The key=value folders of a lake_name, in path order, e.g. ("year", "meeting_key")."""
    return tuple(f.split("=", 1)[0] for f in _lake_parts(name)[2:-1])


def partition_values(name: str) -> dict[str, int]:
    """The key=value folders of a lake_name as ints, e.g. {"year": 2024, "meeting_key": 1229}."""
    return {k: int(v) for k, v in (f.split("=", 1) for f in _lake_parts(name)[2:-1])}


def lake_source(name: str) -> str:
    """The source a lake_name belongs to, e.g. "openf1"."""
    return _lake_parts(name)[0]


def lake_endpoint(name: str) -> str:
    """The endpoint a lake_name belongs to, e.g. "laps"."""
    return _lake_parts(name)[1]


def lake_table_of(name: str) -> str:
    """The lake table a lake_name belongs to, e.g. "openf1/laps"."""
    parts = _lake_parts(name)
    return lake_table(parts[0], parts[1])


def _lake_parts(name: str) -> list[str]:
    parts = name.split("/")
    folders = parts[2:-1]
    if (len(parts) < 4 or not _is_file_name(parts[-1]) or "=" in parts[0] or "=" in parts[1]
            or not folders[0].startswith("year=") or not all("=" in f for f in folders)):
        raise ValueError(f"not a lake_name path: {name!r}")
    return parts


def _is_file_name(name: str) -> bool:
    return name.endswith(".parquet") and len(name) > len(".parquet") and "/" not in name and "=" not in name


def write_parquet(table: pa.Table, path: Path | str) -> Path:
    """Stamp `_extracted_at` and write zstd Parquet, delta-encoding DELTA_COLUMNS."""
    path = Path(path)
    extracted_at = pa.scalar(datetime.now(timezone.utc), _TS)
    table = table.append_column("_extracted_at", pa.repeat(extracted_at, table.num_rows))

    delta = [c for c in table.column_names if c in DELTA_COLUMNS]
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        table, path,
        compression="zstd", compression_level=9,
        use_dictionary=[c for c in table.column_names if c not in delta],
        column_encoding={c: "DELTA_BINARY_PACKED" for c in delta},
    )
    log.info("wrote %s rows to %s (%.2f MB)", f"{table.num_rows:,}", path, path.stat().st_size / 1e6)
    return path
