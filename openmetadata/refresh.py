"""Bring OpenMetadata up to date: every ingestion, in the order lineage needs, in one command.

    .venv\\Scripts\\python openmetadata\\refresh.py [STEP ...] [--dry-run]

Steps (all by default, in this order): apis, bigquery, lake, dbt, reports, airflow. Entities come before the
lineage that points at them (and first of all, the wording people published that dbt lacks is listed, as
the refresh overwrites it): the API endpoints, tables and containers first, then dbt's model
lineage (deleting the model edges dbt no longer has) and its tests' dimensions, the gold tables' data
product and metrics, then the DAGs with their declared edges.
dbt is skipped while dbt/target has no
build and docs (README.md). The Airflow step needs the local stack up (its metadata
database) and runs in the openmetadata/ingestion image, built on first use.

Settings come from openmetadata/.env (OM_BOT_JWT), then the tofu outputs, then the defaults below;
anything already in the environment wins. See README.md for each.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STEPS = ("apis", "bigquery", "lake", "dbt", "reports", "airflow")
IMAGE = "f1data-om-ingestion"
# How OpenMetadata marks the edges its dbt ingestion draws.
DBT_LINEAGE = "DbtLineage"
# The local Astro stack's metadata database and UI (airflow/README.md); the database as the
# ingestion container reaches the host.
DEFAULTS = {
    "OM_HOST_PORT": "http://127.0.0.1:8585/api",  # as om_api.DEFAULT_HOST
    "AIRFLOW_HOST_PORT": "http://localhost:8080",
    "AIRFLOW_DB_HOST_PORT": "host.docker.internal:5432",
    "AIRFLOW_DB_USER": "postgres",
    "AIRFLOW_DB_PASSWORD": "postgres",
    "AIRFLOW_DB_NAME": "postgres",
}
# tofu output -> setting.
TOFU_OUTPUTS = {
    "project_id": "GCP_PROJECT",
    "raw_bucket": "LAKE_BUCKET",
    "bronze_location": "BQ_LOCATION",
    "openmetadata_sa_email": "OM_SERVICE_ACCOUNT",
}
# What the Airflow container is given; localhost there is the container, so the server is the host's.
CONTAINER_ENV = ("OM_HOST_PORT", "OM_BOT_JWT", "AIRFLOW_HOST_PORT", "AIRFLOW_DB_HOST_PORT", "AIRFLOW_DB_USER",
                 "AIRFLOW_DB_PASSWORD", "AIRFLOW_DB_NAME")


def read_env_file(text: str) -> dict[str, str]:
    """NAME=value lines; comments and blank lines skipped, values taken as written."""
    found = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            found[name.strip()] = value.strip()
    return found


def settings(environ: dict[str, str], env_file: dict[str, str], tofu: dict[str, str]) -> dict[str, str]:
    """Defaults, then tofu outputs, then .env, then the environment: later wins."""
    merged = dict(DEFAULTS)
    merged |= {TOFU_OUTPUTS[k]: v for k, v in tofu.items() if k in TOFU_OUTPUTS}
    merged |= env_file
    known = set(merged) | set(TOFU_OUTPUTS.values()) | {n for names in NEEDS.values() for n in names} | {"GOOGLE_CLOUD_PROJECT"}
    merged |= {k: v for k, v in environ.items() if k in known}
    merged.setdefault("GOOGLE_CLOUD_PROJECT", merged.get("GCP_PROJECT", ""))
    merged.setdefault("DBT_TARGET", (ROOT / "dbt" / "target").as_posix())
    return merged


SECRETS = ("OM_BOT_JWT", "AIRFLOW_DB_PASSWORD")
# In .env for suggestions.py only; no command here gets it.
WITHHELD = ("OM_REVIEWER_JWT", "OM_REQUESTER_JWT")
# What each step's commands and workflows read.
NEEDS = {
    "apis": ("OM_HOST_PORT", "OM_BOT_JWT"),
    "bigquery": ("OM_HOST_PORT", "OM_BOT_JWT", "GCP_PROJECT", "BQ_LOCATION", "OM_SERVICE_ACCOUNT"),
    "lake": ("OM_HOST_PORT", "OM_BOT_JWT", "GCP_PROJECT", "LAKE_BUCKET", "OM_SERVICE_ACCOUNT"),
    "dbt": ("OM_HOST_PORT", "OM_BOT_JWT", "DBT_TARGET"),
    "reports": ("OM_HOST_PORT", "OM_BOT_JWT", "GCP_PROJECT"),
    "airflow": CONTAINER_ENV,
}


def missing(steps, conf: dict[str, str]) -> list[str]:
    return sorted({name for step in steps for name in NEEDS[step] if not conf.get(name)})


def for_container(value: str) -> str:
    return value.replace("localhost", "host.docker.internal").replace("127.0.0.1", "host.docker.internal")


def commands(steps, conf: dict[str, str], *, python: str, metadata: str, dbt_ready: bool) -> list[list[str]]:
    """The commands each step runs, in order. Paths are relative to openmetadata/."""
    run = []
    if dbt_ready and {"bigquery", "dbt"} & set(steps):
        # Before either changes a table: that ends the open suggestions on it, and dbt's text overwrites
        # what people published.
        run.append([python, "approved_wording.py"])
    for step in STEPS:
        if step not in steps:
            continue
        if step == "apis":
            run.append([python, "register_apis.py"])
        elif step == "bigquery":
            run.append([metadata, "ingest", "-c", "workflows/bigquery.yaml"])
        elif step == "lake":
            run.append(["gcloud", "storage", "ls", f"gs://{conf['LAKE_BUCKET']}/**",
                        f"--impersonate-service-account={conf['OM_SERVICE_ACCOUNT']}", ">", "generated/objects.txt"])
            run.append([python, "write_lake_manifest.py", "generated/objects.txt"])
            run.append([metadata, "ingest", "-c", "workflows/gcs.yaml"])
        elif step == "dbt" and dbt_ready:
            run.append([metadata, "ingest", "-c", "workflows/dbt.yaml"])
            run.append([python, "refresh.py", "--after-dbt"])
            run.append([python, "classify_tests.py"])
        elif step == "reports":
            run.append([python, "register_reports.py"])
        elif step == "airflow":
            env = []
            for name in CONTAINER_ENV:
                if name in SECRETS:  # passed on from this process's environment, never on the command line
                    env += ["-e", name]
                else:  # AIRFLOW_HOST_PORT is for links opened in a browser, so it stays as given
                    env += ["-e", f"{name}={conf[name] if name == 'AIRFLOW_HOST_PORT' else for_container(conf[name])}"]
            docker = ["docker", "run", "--rm", "--add-host=host.docker.internal:host-gateway",
                      "-v", f"{(HERE / 'workflows').as_posix()}:/om/workflows:ro"]
            preflight = f"{(HERE / 'ingestion' / 'preflight.py').as_posix()}:/om/preflight.py:ro"
            # Before any edge is deleted: the workflow starts (config, OpenMetadata and its token, the
            # Airflow DB), so a connector run that can't start doesn't leave every DAG without lineage.
            run.append([*docker, "-v", preflight, *env, "--entrypoint", "python", IMAGE,
                        "preflight.py", "workflows/airflow.yaml"])
            run.append([python, "refresh.py", "--clear-dag-lineage"])
            run.append([*docker, *env, IMAGE, "ingest", "-c", "workflows/airflow.yaml"])
    return run


def clear_dag_lineage(api) -> int:
    """Delete the edges the Airflow connector drew, every DAG's at once, before it draws them again.

    So an edge a declaration no longer lists goes (the workflow's overrideLineage can't do this: see
    workflows/airflow.yaml). Returns how many DAGs were cleared.
    """
    from f1data.openmetadata import PIPELINE_SERVICE

    found = api._call("GET", f"/v1/pipelines?service={PIPELINE_SERVICE}&limit=1000")
    for pipeline in found.get("data", []):
        api._call("DELETE", f"/v1/lineage/pipeline/{pipeline['id']}/type/PipelineLineage")
    return len(found.get("data", []))


def prune_dbt_lineage(api, parents: dict[str, set[str]]) -> list[tuple[str, str]]:
    """Delete the edges dbt's ingestion drew into a table from tables its model no longer reads.

    The ingestion only adds edges. `parents` is f1data.openmetadata.dbt_model_parents of the manifest
    just ingested. Goes through every table in the datasets dbt builds into, so one whose model is gone
    loses its edges too. Edges from anything but dbt (a DAG, one drawn by hand) stay. Returns the
    (from, to) FQNs deleted.
    """
    pruned = []
    for dataset in sorted({model.rpartition(".")[0] for model in parents}):
        schema = urllib.parse.quote(dataset, safe="")
        for table in api._call("GET", f"/v1/tables?databaseSchema={schema}&limit=1000").get("data", []):
            table_id, reads = table["id"], parents.get(table["fullyQualifiedName"], set())
            found = api._call("GET", f"/v1/lineage/table/{table_id}?upstreamDepth=1&downstreamDepth=0")
            fqns = {node["id"]: node["fullyQualifiedName"] for node in found.get("nodes") or []}
            for edge in found.get("upstreamEdges") or []:
                source_id = edge["fromEntity"]
                if (edge.get("lineageDetails") or {}).get("source") != DBT_LINEAGE or source_id not in fqns:
                    continue
                if edge["toEntity"] == table_id and fqns[source_id] not in reads:
                    try:
                        api._call("DELETE", f"/v1/lineage/table/{source_id}/table/{table_id}")
                    except urllib.error.HTTPError as e:
                        if e.code != 404:  # already gone
                            raise
                    pruned.append((fqns[source_id], table["fullyQualifiedName"]))
    return pruned


def sync_metrics(api, manifest: dict) -> tuple[list[str], list[str]]:
    """Bring changed descriptions of dbt's metrics over: the ingestion leaves one that is already there.

    Returns the metrics changed, and what is left to do by hand: a new label, as the bot isn't allowed to
    rename, and metrics dbt doesn't have, which may be someone's own.
    """
    from om_api import description_of

    wanted = {m["name"]: m for m in manifest["metrics"].values()}
    changed, by_hand = [], []
    for metric in api._call("GET", "/v1/metrics?limit=1000")["data"]:
        name, current = metric["name"], metric.get("description")
        if name not in wanted:
            by_hand.append(f"{name}: not in dbt, delete it if it was")
            continue
        label, description = wanted[name]["label"] or name, wanted[name]["description"].strip()
        if metric.get("displayName") != label:
            by_hand.append(f"{name}: rename to {label!r}")
        if description_of(metric) != description:
            change = {"op": "add" if current is None else "replace", "path": "/description", "value": description}
            api._call("PATCH", f"/v1/metrics/{metric['id']}", [change])
            changed.append(name)
    return changed, by_hand


def sync_source_descriptions(api, manifest: dict) -> list[str]:
    """Bring changed descriptions of dbt's sources (bronze) over: the ingestion only fills in empty ones."""
    from approved_wording import dbt_descriptions
    from om_api import description_of

    sources = dbt_descriptions({"nodes": {}, "sources": manifest["sources"], "metrics": {}})
    changed = []
    for schema in sorted({name.rpartition(".")[0] for name, _ in sources}):
        path = f"/v1/tables?databaseSchema={urllib.parse.quote(schema, safe='')}&fields=columns&limit=1000"
        for table in api._call("GET", path)["data"]:
            name, patch = table["fullyQualifiedName"], []
            places = [(None, "/description", table)]
            places += [(c["name"], f"/columns/{i}/description", c) for i, c in enumerate(table.get("columns", []))]
            for column, place, stored in places:
                text = sources[name, column].text.strip() if (name, column) in sources else ""
                if text and description_of(stored) != text:
                    patch.append({"op": "replace" if "description" in stored else "add", "path": place, "value": text})
            if patch:
                api._call("PATCH", f"/v1/tables/{table['id']}", patch)
                changed.append(name)
    return changed


def tofu_outputs() -> dict[str, str]:
    """The tofu outputs, or none when tofu isn't set up here (settings then come from the environment)."""
    tofu = shutil.which("tofu")
    if not tofu:
        return {}
    infra = ROOT / "infra" / "terraform"
    var_file = ["-var-file=prod.tfvars"] if (infra / "prod.tfvars").exists() else []
    done = subprocess.run([tofu, f"-chdir={infra}", "output", *var_file, "-json"], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return {}
    return {k: v["value"] for k, v in json.loads(done.stdout).items() if isinstance(v.get("value"), str)}


def _venv_tool(venv: str, name: str) -> str:
    folder = ROOT / venv / ("Scripts" if os.name == "nt" else "bin")
    found = shutil.which(name, path=str(folder))
    return found or str(folder / name)


def _run(command: list[str], env: dict[str, str]) -> None:
    print("+", " ".join(command), flush=True)
    # gcloud is a .cmd on Windows: run it by its resolved path, not through a shell.
    command = [shutil.which(command[0]) or command[0], *command[1:]]
    if ">" in command:
        i = command.index(">")
        with open(HERE / command[i + 1], "w", encoding="utf-8") as out:
            subprocess.run(command[:i], cwd=HERE, env=env, stdout=out, check=True)
    else:
        subprocess.run(command, cwd=HERE, env=env, check=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("steps", nargs="*", metavar="STEP", help=f"some of {', '.join(STEPS)} (default: all)")
    parser.add_argument("--dry-run", action="store_true", help="print the commands, run nothing")
    parser.add_argument("--clear-dag-lineage", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--after-dbt", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.clear_dag_lineage or args.after_dbt:  # commands of the airflow and dbt steps
        sys.path.insert(0, str(HERE))
        from om_api import DEFAULT_HOST, OpenMetadataApi

        api = OpenMetadataApi(os.environ.get("OM_HOST_PORT", DEFAULT_HOST), os.environ["OM_BOT_JWT"])
        if args.clear_dag_lineage:
            print(f"cleared the lineage of {clear_dag_lineage(api)} DAGs")
        if args.after_dbt:
            from f1data.openmetadata import dbt_model_parents

            manifest = json.loads((Path(os.environ["DBT_TARGET"]) / "manifest.json").read_text(encoding="utf-8"))
            pruned = prune_dbt_lineage(api, dbt_model_parents(manifest))
            print(f"deleted {len(pruned)} dbt edges the manifest no longer has")
            for source, model in pruned:
                print(f"  {source} -> {model}")
            print(f"updated the descriptions of {len(sync_source_descriptions(api, manifest))} source tables")
            changed, by_hand = sync_metrics(api, manifest)
            print(f"updated the description of {len(changed)} metrics")
            for line in by_hand:
                print(f"  by hand, metric {line}")
            from approved_wording import save_ingested

            save_ingested(manifest)
        return 0
    unknown = [s for s in args.steps if s not in STEPS]
    if unknown:
        parser.error(f"unknown steps {unknown}; choose from {', '.join(STEPS)}")
    env_file = HERE / ".env"
    conf = settings(dict(os.environ), read_env_file(env_file.read_text(encoding="utf-8")) if env_file.exists() else {},
                    tofu_outputs())
    steps = args.steps or list(STEPS)
    absent = missing(steps, conf)
    if absent and not args.dry_run:
        parser.error(f"not set (openmetadata/.env, tofu outputs or the environment): {', '.join(absent)}")
    conf |= {name: f"<{name}>" for name in absent}
    target = Path(conf["DBT_TARGET"])
    # workflows/dbt.yaml reads the build's manifest and run results and the catalog in docs/.
    dbt_ready = all((target / f).exists() for f in ("manifest.json", "run_results.json", "docs/catalog.json"))
    run = commands(steps, conf, python=sys.executable, metadata=_venv_tool(".venv-om", "metadata"),
                   dbt_ready=dbt_ready)
    if "dbt" in (steps) and not dbt_ready:
        print(f"dbt: no build and docs in {conf['DBT_TARGET']}, skipped (README.md: dbt)")
    if args.dry_run:
        for command in run:
            print(" ".join(command))
        return 0
    env = {name: value for name, value in (os.environ | conf).items() if name not in WITHHELD}
    (HERE / "generated").mkdir(exist_ok=True)
    if "airflow" in (steps):
        image = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
        if image.returncode != 0:
            _run(["docker", "build", "-t", IMAGE, str(HERE / "ingestion")], env)
    for command in run:
        _run(command, env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
