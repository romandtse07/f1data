"""Season history from Jolpica: the calendar, results, qualifying, sprints and final standings.

One file per endpoint per season:

    seasons = list_seasons()
    tables = pull_season(2024)                      # {endpoint: table}, endpoints with rows only
    for endpoint, table in tables.items():
        name = lake_name(jolpica.SOURCE, endpoint, 2024)

Rows keep Jolpica's own keys (season, round, driver_id...), typed, plus the record as
JSON in `payload`. Matching them to OpenF1's meeting/session keys is left to silver.
Jolpica sends every value as a string, positions and points included; dbt types the rest.

Standings are each season's final table only (after its last round); per-round standings
would cost a request per round, and silver can rebuild them from results.
"""
import json
from dataclasses import dataclass

import pyarrow as pa

from f1data.jolpica.api import iter_pages


@dataclass(frozen=True)
class _Endpoint:
    path: str                 # under the season: "results" -> 2024/results
    table_key: str            # MRData key holding the list: "RaceTable"
    list_key: str             # the list in it: "Races"
    rows_key: str | None      # list in each item that holds the rows; None: the items are the rows
    ids: tuple[tuple[str, str], ...]  # (column, "Object.field" in a row) kept as typed key columns


_RESULT_IDS = (("driver_id", "Driver.driverId"), ("constructor_id", "Constructor.constructorId"))

ENDPOINTS: dict[str, _Endpoint] = {
    "races": _Endpoint("races", "RaceTable", "Races", None, (("circuit_id", "Circuit.circuitId"),)),
    "results": _Endpoint("results", "RaceTable", "Races", "Results", _RESULT_IDS),
    "qualifying": _Endpoint("qualifying", "RaceTable", "Races", "QualifyingResults", _RESULT_IDS),
    "sprint": _Endpoint("sprint", "RaceTable", "Races", "SprintResults", _RESULT_IDS),
    "driver_standings": _Endpoint(
        "driverstandings", "StandingsTable", "StandingsLists", "DriverStandings", (("driver_id", "Driver.driverId"),)
    ),
    "constructor_standings": _Endpoint(
        "constructorstandings", "StandingsTable", "StandingsLists", "ConstructorStandings",
        (("constructor_id", "Constructor.constructorId"),),
    ),
}


def schema(endpoint: str) -> pa.Schema:
    """season, round, the endpoint's id columns, payload."""
    ids = [(col, pa.string()) for col, _ in ENDPOINTS[endpoint].ids]
    return pa.schema([("season", pa.int16()), ("round", pa.int16()), *ids, ("payload", pa.string())])


def list_seasons() -> list[int]:
    """Every season Jolpica has, oldest first (may include one whose races haven't run yet)."""
    seasons = {int(s["season"]) for page in iter_pages("seasons") for s in page["SeasonTable"]["Seasons"]}
    return sorted(seasons)


def pull_endpoint(endpoint: str, season: int) -> pa.Table | None:
    """One season of an endpoint as a table; None if Jolpica has no rows for it."""
    spec = ENDPOINTS[endpoint]
    rows = [row for page in iter_pages(f"{season}/{spec.path}") for row in _rows(spec, page)]
    return pa.Table.from_pylist(rows, schema=schema(endpoint)) if rows else None


def pull_season(season: int) -> dict[str, pa.Table]:
    """Every endpoint's table for one season; endpoints with no rows (e.g. sprint before 2021) are left out."""
    tables = {endpoint: pull_endpoint(endpoint, season) for endpoint in ENDPOINTS}
    return {endpoint: table for endpoint, table in tables.items() if table is not None}


def _rows(spec: _Endpoint, page: dict) -> list[dict]:
    rows = []
    for item in page[spec.table_key][spec.list_key]:
        records = [item] if spec.rows_key is None else item.get(spec.rows_key, [])
        for record in records:
            row = {"season": int(item["season"]), "round": int(item["round"])}
            row.update({col: _dig(record, path) for col, path in spec.ids})
            row["payload"] = json.dumps(record, separators=(",", ":"))
            rows.append(row)
    return rows


def _dig(record: dict, path: str) -> str | None:
    value = record
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value
