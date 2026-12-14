"""Pull OpenF1 data and shape it into typed Arrow tables.

Which filters to pull with (all at once, per meeting, per session) is the
caller's choice; writing the tables out is f1data.lake's job.

Dims come back as records. Split them at the grain they were pulled, so a
re-run only overwrites what it re-pulled:

    meetings = pull_dim("meetings")
    tables = split_by_year("drivers", pull_dim("drivers"), meeting_years(meetings))          # whole history
    tables = split_by_meeting("laps", pull_dim("laps", meeting_key=1229), meeting_years(meetings))  # one meeting

Facts are pulled per session from a session record:

    session = list_sessions(2023)[0]
    table = pull_fct_session("car_data", session)
"""
import io
import json
import logging
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta

import pyarrow as pa
import pyarrow.csv as pacsv

from f1data.openf1.api import DimEndpoint, FactEndpoint, get_openf1_dim, iter_openf1_fct

log = logging.getLogger(__name__)

# Telemetry starts ~1h before a race's official start and runs past its end.
SESSION_PADDING = timedelta(minutes=90)
# Year a row lands under when neither it nor its meeting says which year it is.
UNKNOWN_YEAR = 0

_TS = pa.timestamp("us", tz="UTC")
# Column of a dim file holding the whole record as JSON.
PAYLOAD_COLUMN = "payload"
_KEYS: dict[str, pa.DataType] = {
    "date": _TS,
    "session_key": pa.int32(),
    "meeting_key": pa.int32(),
    "driver_number": pa.int16(),
}

FCT_COLUMNS: dict[FactEndpoint, dict[str, pa.DataType]] = {
    # n_gear is int16, not int8: testing sessions carry 255 as a no-gear sentinel; dbt nulls it.
    "car_data": {**_KEYS, "rpm": pa.int32(), "speed": pa.int16(), "n_gear": pa.int16(),
                 "throttle": pa.int16(), "brake": pa.int16(), "drs": pa.int16()},
    "location": {**_KEYS, "x": pa.int32(), "y": pa.int32(), "z": pa.int32()},
    # Gaps can be text such as "+1 LAP"; dbt parses them.
    "intervals": {**_KEYS, "gap_to_leader": pa.string(), "interval": pa.string()},
}
FCT_ENDPOINTS: tuple[FactEndpoint, ...] = tuple(FCT_COLUMNS)

# Typed key columns each dim's files carry, in _KEYS order; everything else stays in `payload`.
# Fixed per endpoint so every file of a dim has one schema, whatever rows it holds.
_SKD = ("session_key", "meeting_key", "driver_number")
DIM_KEYS: dict[DimEndpoint, tuple[str, ...]] = {
    "meetings": ("meeting_key",),
    "sessions": ("session_key", "meeting_key"),
    "drivers": _SKD,
    "session_result": _SKD,
    "starting_grid": _SKD,
    "championship_drivers": _SKD,
    "championship_teams": ("session_key", "meeting_key"),
    "stints": _SKD,
    "laps": _SKD,
    "overtakes": ("date", "session_key", "meeting_key"),
    "weather": ("date", "session_key", "meeting_key"),
    "pit": ("date", *_SKD),
    "position": ("date", *_SKD),
    "race_control": ("date", *_SKD),
    "team_radio": ("date", *_SKD),
}


def list_sessions(year: int) -> list[dict]:
    resp = get_openf1_dim("sessions", year=year)
    return resp.json() if resp is not None else []


def pull_dim(endpoint: DimEndpoint, **filters) -> list[dict] | None:
    """Rows for the endpoint matching equality filters (none = all history). None if empty.

    Raises TooMuchDataError if OpenF1 refuses the query as too large; narrow the filters.
    """
    resp = get_openf1_dim(endpoint, **filters)
    if resp is None:
        log.info("%s %s: no data", endpoint, filters or "")
        return None
    records = resp.json()
    log.info("%s %s: pulled %s rows", endpoint, filters or "", f"{len(records):,}")
    return records


def pull_fct_session(endpoint: FactEndpoint, session: dict) -> pa.Table | None:
    """One session's telemetry as a single table, sorted by driver and time. None if empty.

    The session window (padded both sides) is pulled in time chunks; any chunk
    OpenF1 rejects as too large is split until it succeeds.
    """
    start = datetime.fromisoformat(session["date_start"]) - SESSION_PADDING
    end = datetime.fromisoformat(session["date_end"]) + SESSION_PADDING
    columns = FCT_COLUMNS[endpoint]

    # Each response becomes an Arrow table right away, so raw CSV never piles up in memory.
    chunks = [_csv_to_table(resp.content, columns, endpoint)
              for resp in iter_openf1_fct(endpoint, session["session_key"], start, end)]
    if not chunks:
        log.info("%s: no data for session %s", endpoint, session["session_key"])
        return None

    table = pa.concat_tables(chunks).sort_by([("driver_number", "ascending"), ("date", "ascending")])
    log.info("%s: pulled %s rows for session %s", endpoint, f"{table.num_rows:,}", session["session_key"])
    return table


def meeting_years(meetings: list[dict]) -> dict[int, int]:
    """meeting_key -> year, from the meetings records."""
    return {m["meeting_key"]: m["year"] for m in meetings}


def session_year(session: dict) -> int:
    return session.get("year") or datetime.fromisoformat(session["date_start"]).year


def split_by_year(
        endpoint: DimEndpoint, records: list[dict], meeting_years: dict[int, int]
    ) -> dict[int, pa.Table]:
    """Group dim records by year and type each group as a table.

    The year is the row's own `year` if it has one, else its meeting's year.
    Rows with neither go under UNKNOWN_YEAR rather than being dropped.
    """
    groups: dict[int, list[dict]] = defaultdict(list)
    for r in records:
        groups[_row_year(r, meeting_years)].append(r)
    if UNKNOWN_YEAR in groups:
        log.warning("%s rows have no known year, kept under year=%s", len(groups[UNKNOWN_YEAR]), UNKNOWN_YEAR)
    return {year: dim_table(endpoint, rows) for year, rows in sorted(groups.items())}


def split_by_meeting(
        endpoint: DimEndpoint, records: list[dict], meeting_years: dict[int, int]
    ) -> dict[tuple[int, int], pa.Table]:
    """Group dim records by (year, meeting_key), for dims pulled and written per meeting.

    Writing at the grain they were pulled means re-pulling one meeting only replaces
    that meeting's file. Rows with no meeting_key are logged and dropped.
    """
    groups: dict[tuple[int, int], list[dict]] = defaultdict(list)
    orphans = 0
    for r in records:
        if r.get("meeting_key") is None:
            orphans += 1
            continue
        groups[(_row_year(r, meeting_years), r["meeting_key"])].append(r)
    if orphans:
        log.warning("%s rows have no meeting_key, dropped", orphans)
    return {key: dim_table(endpoint, rows) for key, rows in sorted(groups.items())}


def _row_year(record: dict, meeting_years: dict[int, int]) -> int:
    return record.get("year") or meeting_years.get(record.get("meeting_key"), UNKNOWN_YEAR)


def dim_table(endpoint: DimEndpoint, records: list[dict]) -> pa.Table:
    """The endpoint's DIM_KEYS as typed columns plus the whole record as JSON in `payload`.

    dbt parses the rest. A key a row lacks is null, so every file of a dim has one schema.
    """
    cols: dict[str, pa.Array] = {}
    for key in DIM_KEYS[endpoint]:
        typ = _KEYS[key]
        values = [r.get(key) for r in records]
        if typ == _TS:
            values = [datetime.fromisoformat(v) if v else None for v in values]
        cols[key] = pa.array(values, type=typ)
    cols[PAYLOAD_COLUMN] = pa.array([json.dumps(r, separators=(",", ":")) for r in records], pa.string())
    return pa.table(cols)


def dim_records(payloads: Iterable[str]) -> list[dict]:
    """Dim records back from their files' PAYLOAD_COLUMN values: the records as pulled."""
    return [json.loads(p) for p in payloads]


def _csv_to_table(body: bytes, columns: dict[str, pa.DataType], endpoint: str) -> pa.Table:
    """Parse a CSV chunk into the pinned schema plus an `extras` JSON column.

    Columns the schema doesn't know go into `extras` instead of being dropped.
    Known columns that are missing come back as nulls.
    """
    raw = pacsv.read_csv(io.BytesIO(body), convert_options=pacsv.ConvertOptions(column_types=columns))
    unknown = [c for c in raw.column_names if c not in columns]
    missing = [c for c in columns if c not in raw.column_names]
    if unknown:
        log.warning("%s: unexpected columns %s, kept in extras", endpoint, unknown)
    if missing:
        log.warning("%s: expected columns %s missing, written as null", endpoint, missing)

    arrays = [raw[c] if c in raw.column_names else pa.nulls(raw.num_rows, t) for c, t in columns.items()]
    if unknown:
        extras = [json.dumps(row, default=str) for row in raw.select(unknown).to_pylist()]
        arrays.append(pa.array(extras, pa.string()))
    else:
        arrays.append(pa.nulls(raw.num_rows, pa.string()))
    schema = pa.schema([*columns.items(), ("extras", pa.string())])
    return pa.table(arrays, schema=schema)
