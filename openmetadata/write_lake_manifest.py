"""Write the GCS connector's manifest of lake tables from a listing of the bucket.

The listing is one object per line, as `gcloud storage ls` prints it (gs://<bucket>/<path>) or
bare paths; partition keys come from the names (f1data.openmetadata.lake_manifest).

    .venv\\Scripts\\python openmetadata\\write_lake_manifest.py LISTING.txt [--out PATH]

Reads LAKE_BUCKET from the environment. The default output is the path gcs.yaml reads.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from f1data.external_tables import LAKE_TABLES
from f1data.openmetadata import lake_manifest, lake_partition_keys

DEFAULT_OUT = Path(__file__).parent / "generated" / "lake_manifest.json"


def object_names(lines, bucket: str):
    """Paths in the bucket from a listing; folder lines (ending in "/") and blanks are dropped."""
    prefix = f"gs://{bucket}/"
    for line in lines:
        name = line.strip()
        if name.startswith(prefix):
            name = name[len(prefix):]
        elif name.startswith("gs://"):
            raise ValueError(f"object outside gs://{bucket}: {name}")
        if name and not name.endswith("/") and not name.endswith(":"):
            yield name


def write_manifest(lines, bucket: str, out: Path) -> list[str]:
    """Write the manifest; returns the lake tables with no files yet, which it leaves out."""
    keys = lake_partition_keys(object_names(lines, bucket))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(lake_manifest(bucket, keys), indent=2) + "\n", encoding="utf-8")
    return [t for t in LAKE_TABLES if t not in keys]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("listing", type=Path, help="bucket listing, one object per line")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    bucket = os.environ.get("LAKE_BUCKET")
    if not bucket:
        parser.error("set LAKE_BUCKET")
    with args.listing.open(encoding="utf-8-sig") as f:
        empty = write_manifest(f, bucket, args.out)
    print(f"wrote {args.out}")
    if empty:
        print(f"no files yet, left out: {', '.join(empty)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
