"""Write f1data tables as lake files: object layout and Parquet encoding.

Writes to a local path only. Where that path lives (temp dir, bucket) is the caller's call:

    name = lake_name("laps", 2024)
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


def lake_name(endpoint: str, year: int, *, meeting_key: int | None = None, session_key: int | None = None) -> str:
    """endpoint/year=YYYY[/meeting_key=N | /session_key=N]/part-0.parquet.

    Fixed per key, so a re-run overwrites exactly the file it covers. Name at the
    grain you pulled: a file written from one meeting's rows must carry meeting_key,
    or it replaces the whole year.
    """
    if meeting_key is not None and session_key is not None:
        raise ValueError("pass meeting_key or session_key, not both")
    parts = [endpoint, f"year={year}"]
    if meeting_key is not None:
        parts.append(f"meeting_key={meeting_key}")
    if session_key is not None:
        parts.append(f"session_key={session_key}")
    return "/".join([*parts, FILE_NAME])


def partition_keys(name: str) -> tuple[str, ...]:
    """The key=value folders of a lake_name, in path order, e.g. ("year", "meeting_key")."""
    folders = _lake_parts(name)[1:-1]
    return tuple(f.split("=", 1)[0] for f in folders)


def partition_values(name: str) -> dict[str, int]:
    """The key=value folders of a lake_name as ints, e.g. {"year": 2024, "meeting_key": 1229}."""
    return {k: int(v) for k, v in (f.split("=", 1) for f in _lake_parts(name)[1:-1])}


def lake_endpoint(name: str) -> str:
    """The endpoint a lake_name belongs to, e.g. "laps"."""
    return _lake_parts(name)[0]


def _lake_parts(name: str) -> list[str]:
    parts = name.split("/")
    folders = parts[1:-1]
    if (len(parts) < 3 or parts[-1] != FILE_NAME or not folders[0].startswith("year=")
            or not all("=" in f for f in folders)):
        raise ValueError(f"not a lake_name path: {name!r}")
    return parts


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
