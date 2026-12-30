"""Push Airflow's OpenLineage events (JSON lines) into OpenMetadata as table-level lineage.

OpenMetadata's OpenLineage connector reads only from Kafka or Kinesis, so this goes through its
REST lineage API instead. Mapping is f1data.openmetadata's; this file only talks HTTP. Datasets
it can't resolve, or that OpenMetadata hasn't ingested yet, are reported and skipped.

    .venv\\Scripts\\python openmetadata\\push_lineage.py EVENTS.jsonl [--dry-run]

Reads OM_HOST_PORT, OM_BOT_JWT, LAKE_BUCKET and GCP_PROJECT from the environment (README.md).
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from f1data.openmetadata import (
    CONTAINER,
    TABLE,
    Catalog,
    EntityRef,
    lineage_edges,
    lineage_request,
    read_events,
)

DEFAULT_HOST = "http://localhost:8585/api"
_ENTITY_PATHS = {TABLE: "tables", CONTAINER: "containers"}


class OpenMetadataApi:
    """The two calls this needs, over urllib. `urlopen` is swappable for tests."""

    def __init__(self, host: str, token: str, urlopen=urllib.request.urlopen):
        self.host = host.rstrip("/")
        self.token = token
        self.urlopen = urlopen

    def _call(self, method: str, path: str, body: dict | list | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {
            "Content-Type": "application/json-patch+json" if method == "PATCH" else "application/json",
            "Accept": "application/json",
        }
        if self.token:  # none before logging in
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(f"{self.host}{path}", data=data, method=method, headers=headers)
        with self.urlopen(request) as response:
            raw = response.read()
        return json.loads(raw) if raw else {}

    def entity_id(self, ref: EntityRef) -> str | None:
        """The entity's id, or None if OpenMetadata doesn't have it."""
        path = f"/v1/{_ENTITY_PATHS[ref.type]}/name/{urllib.parse.quote(ref.fqn, safe='')}"
        try:
            return self._call("GET", path)["id"]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def add_lineage(self, body: dict) -> None:
        self._call("PUT", "/v1/lineage", body)


def push(lines, catalog: Catalog, api: OpenMetadataApi | None, out=None) -> dict[str, int]:
    """Send every edge in the events; with no api, only print them. Returns counts."""
    out = out or sys.stdout
    edges, skipped = lineage_edges(read_events(lines), catalog)
    for dataset in sorted(skipped):
        print(f"skip (not ingested by OpenMetadata): {dataset.namespace} {dataset.name}", file=out)
    counts = {"edges": len(edges), "sent": 0, "missing": 0, "skipped_datasets": len(skipped)}
    ids: dict[EntityRef, str | None] = {}
    for edge in edges:
        if api is None:
            print(f"{edge.source.fqn} -> {edge.target.fqn}", file=out)
            continue
        for ref in (edge.source, edge.target):
            if ref not in ids:
                ids[ref] = api.entity_id(ref)
                if ids[ref] is None:
                    print(f"missing in OpenMetadata (ingest it first): {ref.type} {ref.fqn}", file=out)
        source_id, target_id = ids[edge.source], ids[edge.target]
        if source_id is None or target_id is None:
            counts["missing"] += 1
            continue
        api.add_lineage(lineage_request(edge, source_id, target_id))
        counts["sent"] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("events", type=Path, help="OpenLineage JSON-lines file")
    parser.add_argument("--dry-run", action="store_true", help="print the edges, send nothing")
    args = parser.parse_args(argv)

    env = os.environ
    missing = [v for v in ("LAKE_BUCKET", "GCP_PROJECT") + (() if args.dry_run else ("OM_BOT_JWT",)) if not env.get(v)]
    if missing:
        parser.error(f"set {', '.join(missing)}")
    catalog = Catalog(env["LAKE_BUCKET"], env["GCP_PROJECT"])
    api = None if args.dry_run else OpenMetadataApi(env.get("OM_HOST_PORT", DEFAULT_HOST), env["OM_BOT_JWT"])
    with args.events.open(encoding="utf-8-sig") as f:
        counts = push(f, catalog, api)
    print(", ".join(f"{k}: {v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
