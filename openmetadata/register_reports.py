"""Register the gold tables in OpenMetadata as what reports are built on: a data product, and its domain.

Only that grouping is here. The tables, their columns, descriptions and metrics are dbt's
(dbt/models/gold/_gold.yml) and come with its ingestion.

    .venv\\Scripts\\python openmetadata\\register_reports.py [--dry-run]

Reads OM_HOST_PORT, OM_BOT_JWT and GCP_PROJECT from the environment (README.md).
"""

import argparse
import os
import sys
from pathlib import Path

import yaml
from om_api import DEFAULT_HOST, OpenMetadataApi

from f1data.openmetadata import GOLD_DATASET, TABLE, EntityRef, bigquery_table_fqn

GOLD_YML = Path(__file__).resolve().parents[1] / "dbt" / "models" / "gold" / "_gold.yml"
DOMAIN = "formula1"
DATA_PRODUCT = "race_reports"
GOLD_TABLES = (
    "dim_date", "dim_session", "dim_entry", "dim_segment", "dim_lap", "fact_segments", "fact_laps", "fact_place_changes",
    "fact_pit_visits", "fact_battles", "fact_results",
    "fact_penalties", "dim_track_point", "fact_sectors", "dim_sector", "fact_sector_segments",
)


def gold_metrics() -> set[str]:
    models = yaml.safe_load(GOLD_YML.read_text(encoding="utf-8"))["models"]
    return {metric["name"] for model in models for metric in model.get("metrics", [])}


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
                           "fact_place_changes, fact_pit_visits, fact_battles, fact_results and fact_penalties, joined to dim_session, dim_entry, dim_segment and dim_lap on their "
                           "_id columns, and to dim_date on session_date. dim_track_point draws the track, by dim_segment or dim_sector. Laps are flagged, never removed, so every "
                           "filter is the report's to choose.",
        }),
    ]


def asset_requests() -> list[tuple[str, tuple[str, ...]]]:
    """(path, gold tables) for every PUT that attaches tables. A data product takes only its domain's."""
    return [
        (f"/v1/domains/{DOMAIN}/assets/add", GOLD_TABLES),
        (f"/v1/dataProducts/{DATA_PRODUCT}/assets/add", GOLD_TABLES),
    ]


def register(api, project: str) -> int:
    """Returns how many of the gold metrics were there to attach."""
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
    wanted = gold_metrics()
    metrics = [{"id": m["id"], "type": "metric"} for m in api._call("GET", "/v1/metrics?limit=1000")["data"]
               if m["name"] in wanted]
    for path, tables in asset_requests():
        result = api.put(path, {"assets": [{"id": ids[t], "type": TABLE} for t in tables] + metrics})
        if result.get("status", "success") != "success":
            raise RuntimeError(f"{path}: {result}")
    return len(metrics)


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
    attached = register(OpenMetadataApi(os.environ.get("OM_HOST_PORT", DEFAULT_HOST), token), project)
    print(f"{len(GOLD_TABLES)} tables and {attached} of {len(gold_metrics())} metrics in the data product {DATA_PRODUCT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
