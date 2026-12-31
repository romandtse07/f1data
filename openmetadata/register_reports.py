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


UNITS = ("COUNT", "PERCENTAGE")  # of OpenMetadata's own, those used here; it takes others as custom text


class Metric(NamedTuple):
    name: str
    label: str  # as the Power BI measure is named (dbt/BI.md)
    type: str
    unit: str  # one of UNITS, or any other text
    tables: tuple[str, ...]  # the fact first, then the dimensions its filters need
    sql: str  # over the fact table; a dimension's column is written with its table, to be joined
    description: str


PACE_TABLES = ("fact_segments", "dim_lap", "dim_segment", "dim_session", "dim_entry")
PLACE_TABLES = ("fact_place_changes", "dim_entry", "dim_session", "dim_segment")
PACE_FILTERS = (
    "- Filter dim_lap.is_representative, or in-laps, safety car laps and cool-down laps are all in.\n"
    "- Keep qualifying and races apart (dim_session.session_name).\n"
)

METRICS = (
    Metric(
        "pct_vs_field", "% vs field", "RATIO", "PERCENTAGE",
        PACE_TABLES,
        "100 * safe_divide(sum(vs_field_s), sum(field_time_s))",
        "How much slower than the field a team, driver or car is through corners and straights, in percent. "
        "Positive is slower. Answers who is quickest in slow, medium or fast corners (dim_segment.speed_class) or on "
        "the straights.\n\n"
        "- A ratio of sums: never average it, or the rows' own ratios.\n"
        "- The gap between two teams is the difference of their figures.\n"
        + PACE_FILTERS +
        "- For clean air or a tow, filter fact_segments.is_following, not whole laps.",
    ),
    Metric(
        "seconds_a_lap_vs_field", "Seconds a lap vs field", "RATIO", "seconds",
        PACE_TABLES,
        "safe_divide(sum(vs_field_s), count(distinct if(vs_field_s is not null, lap_id, null)))",
        "Seconds a lap a team, driver or car loses to the field. Positive is slower. Over a whole lap, or the part of it "
        "lost in one kind of corner (dim_segment.speed_class).\n\n"
        "- Only for whole laps or kinds of corner. Filtered by fact_segments.is_following or "
        "fact_segments.gap_ahead_s, a lap with a few segments left still counts as one and it comes out too small: "
        "use % vs field there.\n"
        "- Laps differ in length from track to track: use % vs field to compare races.\n"
        + PACE_FILTERS.rstrip(),
    ),
    Metric(
        "corner_exit_vs_field", "Corner exit vs field", "AVERAGE", "km/h",
        PACE_TABLES,
        "avg(if(dim_segment.kind = 'corner', exit_vs_field_kmh, null))",
        "How much faster than the field a team, driver or car leaves the corners: corner exit speed, compared. Positive "
        "is faster, the other way round from the times.\n\n"
        "- Average this, not fact_segments.exit_kmh, which is for one corner at one race.\n"
        "- By kind of corner, group by dim_segment.speed_class.\n"
        + PACE_FILTERS +
        "- Following a car hurts in corners: for clean air filter fact_segments.is_following, not whole laps.",
    ),
    Metric(
        "top_speed_vs_field", "Top speed vs field", "AVERAGE", "km/h",
        PACE_TABLES,
        "avg(if(dim_segment.kind = 'straight', max_vs_field_kmh, null))",
        "How much faster than the field a team, driver or car is at the fastest point of the straights. Positive is "
        "faster.\n\n"
        "- The field's speed has tows in it, so with fact_segments.is_following filtered out most cars are below zero: "
        "compare teams with each other, not with zero.\n"
        "- Average this, not fact_segments.max_kmh. Speeds are sampled a few times a second, so a short peak can be "
        "missed.\n"
        + PACE_FILTERS.rstrip(),
    ),
    Metric(
        "speed_trap_vs_field", "Speed trap vs field", "AVERAGE", "km/h",
        ("fact_laps", "dim_lap", "dim_session", "dim_entry"),
        "avg(speed_trap_vs_field_kmh)",
        "How much faster than the field a team, driver or car is through the speed trap. Positive is faster. Who was "
        "fastest through it in one session is the highest fact_laps.speed_trap_kmh instead.\n\n"
        "- Any tow is in it, and only the whole lap's traffic is there to filter on (dim_lap.share_in_traffic, dry green "
        "race laps only).\n"
        + PACE_FILTERS.rstrip(),
    ),
    Metric(
        "laps", "Laps", "COUNT", "COUNT",
        PACE_TABLES,
        "count(distinct lap_id)",
        "Laps behind a pace figure, once each however many corners are left after filtering. Says how far to trust it: "
        "one corner on one lap is only good to about a tenth of a second.\n\n"
        "- Not a count of laps driven: a lap without segment times isn't in fact_segments. Those are in fact_laps.\n"
        "- Give it the same filters as the figure it goes with.",
    ),
    Metric(
        "net_places", "Net places", "SUM", "COUNT",
        PLACE_TABLES,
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
    Metric(
        "places_won", "Places won", "COUNT", "COUNT",
        PLACE_TABLES,
        "countif(places = 1)",
        "Places a team or driver gained in races and sprints, overtakes and all other ways. What is left after those "
        "lost is Net places.\n\n"
        "- For overtakes on track alone, filter fact_place_changes.reason: a place also comes from another car's stop, "
        "retirement or penalty.\n"
        "- A place won, lost and won again counts twice.\n"
        "- Don't filter dim_lap.is_representative: it leaves out laps where many places change hands.",
    ),
    Metric(
        "places_lost", "Places lost", "COUNT", "COUNT",
        PLACE_TABLES,
        "countif(places = -1)",
        "Places a team or driver lost in races and sprints, as a positive number. Less is better. Where and why: "
        "dim_segment.segment, fact_place_changes.reason.\n\n"
        "- A car that retires loses places as it stops: filter dim_entry.is_classified to leave such cars out.\n"
        "- Places lost after an incident are under on_track or another reason; "
        "fact_place_changes.passed_incident_fault finds them.\n"
        "- Don't filter dim_lap.is_representative: it leaves out laps where many places change hands.",
    ),
)


def unit(text: str) -> dict[str, str]:
    if text in UNITS:
        return {"unitOfMeasurement": text}
    return {"unitOfMeasurement": "OTHER", "customUnitOfMeasurement": text}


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
            **unit(m.unit), "metricExpression": {"language": "SQL", "code": m.sql}, "domains": [DOMAIN],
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
