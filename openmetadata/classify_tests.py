"""Set each dbt test's data quality dimension in OpenMetadata, which its dbt connector leaves empty.

The dimensions are dbt's own (dbt/README.md, "Tests"): `dimension` in a test's meta, else its type's
default in the test_dimensions var. This only copies them, so nothing here changes with a model or test.

    .venv\\Scripts\\python openmetadata\\classify_tests.py [--dry-run]

refresh.py runs it after the dbt workflow, which creates the test cases. Reads OM_HOST_PORT, OM_BOT_JWT
and DBT_TARGET from the environment (README.md).
"""

import argparse
import json
import os
import sys
import urllib.parse
from pathlib import Path

import yaml
from om_api import DEFAULT_HOST, OpenMetadataApi

DBT = Path(__file__).resolve().parents[1] / "dbt"


def type_defaults(project_file: Path = DBT / "dbt_project.yml") -> dict[str, str]:
    return yaml.safe_load(project_file.read_text(encoding="utf-8"))["vars"]["test_dimensions"]


def dimensions(manifest: dict, defaults: dict[str, str]) -> dict[str, str | None]:
    """Test name -> its dimension, None when it has none."""
    found = {}
    for node in manifest["nodes"].values():
        if node["resource_type"] == "test":
            kind = (node.get("test_metadata") or {}).get("name")
            found[node["name"]] = node["config"].get("meta", {}).get("dimension") or defaults.get(kind)
    return found


def _pages(api, path: str):
    after = ""
    while True:
        page = api._call("GET", f"{path}{after}")
        yield from page["data"]
        cursor = page.get("paging", {}).get("after")
        if not cursor:
            return
        after = f"&after={urllib.parse.quote(cursor, safe='')}"


def classify(api, wanted: dict[str, str | None], dry_run: bool = False) -> int:
    """Set the dimension of every test case that has another or none; returns how many."""
    known = {d["name"].lower(): d["id"] for d in _pages(api, "/v1/dataQuality/dimensions?limit=100")}
    unknown = sorted({d for d in wanted.values() if d and d.lower() not in known})
    if unknown:
        raise ValueError(f"not dimensions in OpenMetadata: {', '.join(unknown)}")
    changed = 0
    for case in list(_pages(api, "/v1/dataQuality/testCases?limit=100&fields=dataQualityDimension")):
        dimension = wanted.get(case["name"])
        if not dimension:
            continue
        target = known[dimension.lower()]
        current = case.get("dataQualityDimension")
        if current and current["id"] == target:
            continue
        changed += 1
        if not dry_run:
            api._call("PATCH", f"/v1/dataQuality/testCases/{case['id']}", [{
                "op": "replace" if current else "add", "path": "/dataQualityDimension",
                "value": {"id": target, "type": "dataQualityDimension"},
            }])
    return changed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="count what would change, change nothing")
    args = parser.parse_args(argv)
    token = os.environ.get("OM_BOT_JWT")
    if not token:
        parser.error("set OM_BOT_JWT")
    target = Path(os.environ.get("DBT_TARGET") or DBT / "target")
    wanted = dimensions(json.loads((target / "manifest.json").read_text(encoding="utf-8")), type_defaults())
    for name in sorted(n for n, d in wanted.items() if not d):
        print(f"no dimension: {name} (dbt/README.md: Tests)")
    changed = classify(OpenMetadataApi(os.environ.get("OM_HOST_PORT", DEFAULT_HOST), token), wanted, args.dry_run)
    print(f"{changed} test cases {'to classify' if args.dry_run else 'classified'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
