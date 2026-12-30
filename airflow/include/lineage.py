"""
Table-level lineage: what each task declares it reads and writes, and what it actually does.

Declared: a task's decorator takes `**declare(...)`, which adds OpenMetadata xlets (f1data.openmetadata)
to its inlets and outlets. They're read when the DAG is parsed, so OpenMetadata's Airflow connector
draws the whole graph, table -> DAG -> table, from the serialized DAGs without anything running.

Reported: gcloud_lake, gcloud_bronze and gcloud_external_tables report the lake or bronze table each
call touches (identities are f1data.lineage's), all with one REPORTER, through Airflow's hook lineage
collector; the OpenLineage provider lists them as the task's inputs and outputs. A report of a table
the running task didn't declare is logged as a warning: the declaration has fallen behind the code.

Best effort: a report or check that fails is logged and skipped, never fails the task.
"""

import logging
import os
from collections.abc import Iterable
from typing import NamedTuple

from airflow.sdk.lineage import get_hook_lineage_collector

from f1data.external_tables import BRONZE_DATASET, bronze_table_name
from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId, bigquery_dataset, lake_dataset
from f1data.openmetadata import Catalog, EntityRef, api_endpoint_ref, xlet

log = logging.getLogger(__name__)


class TableLineage:
    """What reports the datasets: the collector keys entries by it, so one instance means one entry per table."""


REPORTER = TableLineage()


def asset_uri(dataset: DatasetId) -> str:
    """The Airflow asset URI the Google provider translates back to this OpenLineage dataset."""
    if dataset.namespace == BIGQUERY_NAMESPACE:
        project, bq_dataset, table = dataset.name.rsplit(".", 2)
        return f"bigquery://{project}/{bq_dataset}/{table}"
    return f"{dataset.namespace}/{dataset.name}"


def report_input(name_dataset, *args) -> None:
    """Report f1data.lineage's `name_dataset(*args)` as an input of the running task."""
    _report(True, name_dataset, args)


def report_output(name_dataset, *args) -> None:
    """Report f1data.lineage's `name_dataset(*args)` as an output of the running task."""
    _report(False, name_dataset, args)


def _report(is_input: bool, name_dataset, args: tuple) -> None:
    # Runs after the data step succeeded: nothing here may fail the task.
    try:
        dataset = name_dataset(*args)
        uri = asset_uri(dataset)
        collector = get_hook_lineage_collector()
        add = collector.add_input_asset if is_input else collector.add_output_asset
        add(context=REPORTER, uri=uri)
    except Exception as e:  # noqa: BLE001 - reporting must never fail the task
        log.warning("lineage: %s%r not reported: %r", name_dataset.__name__, args, e)
        return
    try:
        _check_declared(dataset, is_input)
    except Exception as e:  # noqa: BLE001 - nor may the check
        log.warning("lineage: declaration not checked for %s%r: %r", name_dataset.__name__, args, e)


# Where the bucket and project come from at parse time: the Variables' environment form, as
# sync-airflow-env.ps1 writes them (reading a Variable while parsing would hit the database).
BUCKET_ENV = "AIRFLOW_VAR_RAW_BUCKET"
PROJECT_ENV = "AIRFLOW_VAR_GCP_PROJECT"


class Lake(NamedTuple):
    table: str  # "openf1/laps", or a FILE_FOLDERS folder


class Bronze(NamedTuple):
    source: str
    table: str


class Api(NamedTuple):
    source: str
    endpoint: str


class Flow(NamedTuple):
    """Data that moves inside one task: every input feeds every output."""
    key: str
    reads: tuple
    writes: tuple


def flow(key: str, reads: Iterable = (), writes: Iterable = ()) -> Flow:
    """One flow; `key` must be unique in the DAG unless two tasks' flows are meant to join."""
    return Flow(key, tuple(reads), tuple(writes))


def catalog() -> Catalog | None:
    bucket, project = os.environ.get(BUCKET_ENV), os.environ.get(PROJECT_ENV)
    return Catalog(bucket, project) if bucket and project else None


def entity_ref(dataset, cat: Catalog) -> EntityRef:
    if isinstance(dataset, Api):
        return api_endpoint_ref(dataset.source, dataset.endpoint)
    if isinstance(dataset, Lake):
        found = cat.entity(lake_dataset(cat.bucket, dataset.table))
    elif isinstance(dataset, Bronze):
        found = cat.entity(bigquery_dataset(cat.project, BRONZE_DATASET, bronze_table_name(*dataset)))
    else:
        raise TypeError(f"not a Lake, Bronze or Api dataset: {dataset!r}")
    if found is None:
        raise ValueError(f"{dataset!r} isn't anything OpenMetadata ingests")
    return found


def declare(*flows: Flow, checks: Iterable = (), inlets: Iterable = (), outlets: Iterable = ()) -> dict:
    """inlets and outlets for @task: the flows as OpenMetadata xlets, after the assets given.

    `checks` are what a task only looks at to decide what to do (its own outputs so far, say): they're
    declared so the runtime check knows about them, under a key no outlet has, so they draw no edge.
    Without the bucket and project in the environment (a bare import) it declares no xlets. A dataset
    OpenMetadata doesn't have is a warning and no xlet, never a DAG that fails to import;
    tests/test_lineage_declarations.py fails on it instead.
    """
    cat = catalog()
    if cat is None:
        log.warning("lineage: %s or %s not set, no xlets declared", BUCKET_ENV, PROJECT_ENV)
        return {"inlets": list(inlets), "outlets": list(outlets)}
    ins, outs = list(inlets), list(outlets)
    for f in flows:
        ins += _xlets(f.reads, f.key, cat)
        outs += _xlets(f.writes, f.key, cat)
    ins += _xlets(checks, CHECKS_KEY, cat)
    return {"inlets": ins, "outlets": outs}


def _xlets(datasets: Iterable, key: str, cat: Catalog) -> list[dict]:
    found = []
    for dataset in datasets:
        try:
            found.append(xlet(entity_ref(dataset, cat), key))
        except (TypeError, ValueError) as e:
            log.warning("lineage: %r not declared: %s", dataset, e)
    return found


# The key of what a task only checks: no outlet carries it.
CHECKS_KEY = "checks"


def declared_fqns(task, side: str) -> set[str]:
    """The FQNs a task's xlets name on one side, "inlets" or "outlets"."""
    return {x["fqn"] for x in getattr(task, side) or () if isinstance(x, dict) and "fqn" in x}


def _check_declared(dataset: DatasetId, is_input: bool) -> None:
    """Warn when the running task reads a dataset its inlets don't list, or writes one its outlets don't.

    Writes are checked against outlets alone: a dataset declared only as an input or a check draws no
    edge into it.
    """
    from airflow.sdk import get_current_context

    cat = catalog()
    if cat is None:
        return
    ref = cat.entity(dataset)
    task = get_current_context()["task"]
    side = "inlets" if is_input else "outlets"
    if ref is not None and ref.fqn not in declared_fqns(task, side):
        log.warning("lineage: %s %s %s, which its declare() %s don't list",
                    task.task_id, "read" if is_input else "wrote", ref.fqn, side)
