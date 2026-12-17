#!/bin/bash
# How the Airflow VM is doing, read-only: run on the VM as root (airflow/README.md, "Checking on the VM").
# It's in the checkout the VM pulls, so the VM always runs this file as it is on main.
set -uo pipefail

section() { printf '\n== %s\n' "$1"; }
scheduler=$(docker ps --format '{{.Names}}' | grep -m1 scheduler)
# The CLI prints its log warnings on stdout too; keep only its answer.
af() {
  docker exec "$scheduler" airflow "$@" 2>/dev/null \
    | grep -v -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}T|^You might need|^Run .pip install'
}

section "checkout (what the VM runs)"
git -C /opt/f1data log --oneline -1
echo "last pull: $(systemctl show f1data-pull.service -p Result --value) at $(systemctl show f1data-pull.service -p ExecMainExitTimestamp --value)"

section "containers"
docker ps --format '{{.Names}}  {{.Status}}'
[ -n "$scheduler" ] || { echo "no scheduler container: the stack is down (sudo f1data-astro start)"; exit 1; }

section "import errors"
af dags list-import-errors -o plain || true

section "fia_refused_at (set = fia.com refused; every FIA task stops until it's deleted)"
af variables get fia_refused_at || echo "not set"

section "fia_documents_walk (where the walk is)"
af variables get fia_documents_walk || echo "not set (the walk starts at its beginning)"

section "fia_documents_download: paused?"
af dags list -o plain | awk '$1 == "fia_documents_download" {print "is_paused:", $4}'

section "fia_documents_download: latest runs"
af dags list-runs fia_documents_download -o json | tail -1 | python3 -c '
import collections, json, sys
runs = json.load(sys.stdin)
print("states of the last 30:", dict(collections.Counter(r["state"] for r in runs[:30])))
for r in runs[:5]:
    print(r["run_id"], r["state"])
'

section "FIA documents in the lake, by season"
docker exec "$scheduler" python -c '
import collections
from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Variable
names = GCSHook().list(Variable.get("raw_bucket"), prefix="fia/documents/", match_glob="**.pdf")
for season, n in sorted(collections.Counter(n.split("/")[2] for n in names).items()):
    print(season, n)
' 2>/dev/null | grep '^year='

section "disk"
df -h / | tail -1
