"""Register what reports are built on in OpenMetadata: the gold tables as a data product, and their metrics.

The tables, their columns and descriptions come from dbt's ingestion; a metric's definition is here.
dbt can hold metrics too, but it wants a calendar table and a date on every fact for it, which gold has
no other use for. A metric's description says what an agent or a report has to know to use it: which
way is good, what to filter, how not to add it up. Registering again updates in place; a metric taken
out of METRICS has to be deleted in OpenMetadata by hand.

    .venv\\Scripts\\python openmetadata\\register_reports.py [--dry-run]

Reads OM_HOST_PORT, OM_BOT_JWT and GCP_PROJECT from the environment (README.md).
"""

import argparse
import os
import sys
from typing import NamedTuple

from om_api import DEFAULT_HOST, OpenMetadataApi

from f1data.openmetadata import GOLD_DATASET, TABLE, EntityRef, bigquery_table_fqn

DOMAIN = "formula1"
DATA_PRODUCT = "race_reports"
GOLD_TABLES = ("dim_session", "dim_entry", "dim_segment", "dim_lap", "fact_segments", "fact_laps", "fact_place_changes")


class Metric(NamedTuple):
    name: str
    label: str  # as the Power BI measure is named (dbt/BI.md)
    type: str
    unit: str
    tables: tuple[str, ...]  # the fact first, then the dimensions its filters need
    sql: str  # over the fact table
    description: str


METRICS = (
    Metric(
        "pct_vs_field", "% vs field", "RATIO", "PERCENTAGE",
        ("fact_segments", "dim_lap", "dim_segment", "dim_session", "dim_entry"),
        "100 * safe_divide(sum(vs_field_s), sum(field_time_s))",
        "How much slower than the field a team, driver or car is through corners and straights, in percent. "
        "Positive is slower. Answers who is quickest in slow, medium or fast corners (dim_segment.speed_class) or on "
        "the straights.\n\n"
        "- A ratio of sums: never average it, or the rows' own ratios.\n"
        "- The gap between two teams is the difference of their figures.\n"
        "- Filter dim_lap.is_representative, or in-laps, safety car laps and cool-down laps are all in.\n"
        "- Keep qualifying and races apart (dim_session.session_name).\n"
        "- For clean air or a tow, filter fact_segments.is_following, not whole laps.",
    ),
    Metric(
        "net_places", "Net places", "SUM", "COUNT",
        ("fact_place_changes", "dim_entry", "dim_session", "dim_segment"),
        "sum(places)",
        "Places won less places lost in races and sprints. Positive is places gained. Answers where and why a team or "
        "driver gains and loses places (fact_place_changes.reason, sub_reason, context).\n\n"
        "- Always filter or group by driver or team: each change is there once per car, so over everyone it is zero.\n"
        "- Don't filter dim_lap.is_representative: it leaves out lap 1, stops and safety cars, where many places "
        "change hands.\n"
        "- For a classified car (dim_entry.is_classified) it adds up to grid less finish. A car that retired also "
        "loses places as it stops.\n"
        "- reason is about the car that was passed: places won under retirement are other cars' retirements.",
    ),
)


def entity_requests() -> list[tuple[str, dict]]:
    """(path, body) for every PUT that creates something, the domain before the data product in it."""
    return [
        ("/v1/domains", {
            "name": DOMAIN, "displayName": "Formula 1", "domainType": "Consumer-aligned",
            "description": "Formula 1 data for reports: pace, places won and lost, sessions and entries.",
        }),
        ("/v1/dataProducts", {
            "name": DATA_PRODUCT, "displayName": "Race reports", "domains": [DOMAIN],
            "description": "Where teams gain and lose time and places. A star schema: fact_segments, fact_laps and "
                           "fact_place_changes, joined to dim_session, dim_entry, dim_segment and dim_lap on their "
                           "_id columns. Laps are flagged, never removed, so every filter is the report's to choose.",
        }),
        *(("/v1/metrics", {
            "name": m.name, "displayName": m.label, "description": m.description, "metricType": m.type,
            "unitOfMeasurement": m.unit, "metricExpression": {"language": "SQL", "code": m.sql}, "domains": [DOMAIN],
        }) for m in METRICS),
    ]


def asset_requests() -> list[tuple[str, tuple[str, ...]]]:
    """(path, gold tables) for every PUT that attaches tables. A data product takes only its domain's."""
    return [
        (f"/v1/domains/{DOMAIN}/assets/add", GOLD_TABLES),
        (f"/v1/dataProducts/{DATA_PRODUCT}/assets/add", GOLD_TABLES),
        *((f"/v1/metrics/{m.name}/assets/add", m.tables) for m in METRICS),
    ]


def register(api, project: str) -> None:
    ids = {}
    for table in GOLD_TABLES:
        fqn = bigquery_table_fqn(project, GOLD_DATASET, table)
        ids[table] = api.entity_id(EntityRef(TABLE, fqn))
        if ids[table] is None:
            raise LookupError(f"OpenMetadata has no {fqn}: run the bigquery step first")
    for path, body in entity_requests():
        stored = api.put(path, body)
        # A bot's PUT leaves a description that is already there as it is, without an error (2.1.2).
        if stored["description"] != body["description"]:
            change = {"op": "replace", "path": "/description", "value": body["description"]}
            api._call("PATCH", f"{path}/{stored['id']}", [change])
    for path, tables in asset_requests():
        result = api.put(path, {"assets": [{"id": ids[t], "type": TABLE} for t in tables]})
        if result.get("status", "success") != "success":
            raise RuntimeError(f"{path}: {result}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print what would be sent, send nothing")
    args = parser.parse_args(argv)
    if args.dry_run:
        for path, body in entity_requests():
            print(path, body["name"])
        for path, tables in asset_requests():
            print(path, ", ".join(tables))
        return 0
    token, project = os.environ.get("OM_BOT_JWT"), os.environ.get("GCP_PROJECT")
    if not token or not project:
        parser.error("set OM_BOT_JWT and GCP_PROJECT")
    register(OpenMetadataApi(os.environ.get("OM_HOST_PORT", DEFAULT_HOST), token), project)
    print(f"{len(GOLD_TABLES)} tables in the data product {DATA_PRODUCT}, {len(METRICS)} metrics registered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
