"""The lineage the DAGs declare (include/lineage.py's declare), read back as OpenMetadata's Airflow connector does.

Each DAG is built from its file with a test bucket and project; the edges are every inlet joined to
every outlet with the same key across the DAG's tasks, which is how the connector draws them.
"""

import importlib.util
import inspect
import logging
import sys
from collections import defaultdict
from pathlib import Path

import pytest

from f1data.external_tables import LAKE_TABLES, bronze_table_name
from f1data.lake import split_lake_table
from f1data.openmetadata import (
    API_ENDPOINT,
    CONTAINER,
    FILE_FOLDERS,
    TABLE,
    api_endpoint_fqn,
    api_endpoints,
    bigquery_table_fqn,
    lake_container_fqn,
)

pytest.importorskip("airflow.sdk")

ROOT = Path(__file__).parents[1]
DAGS_DIR = ROOT / "airflow" / "dags"
BUCKET, PROJECT = "bkt", "proj"


def lake(table):
    return lake_container_fqn(BUCKET, table)


def bronze(source, table):
    return bigquery_table_fqn(PROJECT, "bronze", bronze_table_name(source, table))


@pytest.fixture(scope="module")
def dags():
    """Every DAG under airflow/dags, by dag_id, built with the test bucket and project."""
    mp = pytest.MonkeyPatch()
    mp.setenv("AIRFLOW_VAR_RAW_BUCKET", BUCKET)
    mp.setenv("AIRFLOW_VAR_GCP_PROJECT", PROJECT)
    mp.syspath_prepend(str(ROOT / "airflow"))
    found = {}
    # declare() skips what OpenMetadata doesn't have with a warning; here that's a failure.
    warnings = []
    handler = logging.Handler(logging.WARNING)
    handler.emit = warnings.append
    logging.getLogger("include.lineage").addHandler(handler)
    try:
        for path in sorted(DAGS_DIR.rglob("*.py")):
            name = "declared_" + "_".join(path.relative_to(DAGS_DIR).with_suffix("").parts)
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for value in vars(module).values():
                # A @dag function: defined in the file and wrapped; calling it builds the DAG.
                if inspect.isfunction(value) and value.__module__ == name and hasattr(value, "__wrapped__"):
                    dag = value()
                    found[dag.dag_id] = dag
    finally:
        mp.undo()
        logging.getLogger("include.lineage").removeHandler(handler)
    assert [w.getMessage() for w in warnings] == []
    return found


def xlets(task, side):
    return [x for x in getattr(task, side) or () if isinstance(x, dict)]


@pytest.fixture(scope="module")
def edges(dags):
    """{(from fqn, to fqn): dag_ids} over every DAG."""
    found = defaultdict(set)
    for dag_id, dag in dags.items():
        inlets, outlets = defaultdict(set), defaultdict(set)
        for task in dag.tasks:
            for x in xlets(task, "inlets"):
                inlets[x["key"]].add(x["fqn"])
            for x in xlets(task, "outlets"):
                outlets[x["key"]].add(x["fqn"])
        for key, sources in inlets.items():
            for source in sources:
                for target in outlets.get(key, ()):
                    found[(source, target)].add(dag_id)
    return found


def test_every_dag_declares_what_it_writes(dags):
    assert dags
    silent = [d for d, dag in dags.items() if not any(xlets(t, "outlets") for t in dag.tasks)]
    assert silent == []


def test_every_lake_table_and_file_folder_has_a_writer(dags):
    written = {x["fqn"] for dag in dags.values() for t in dag.tasks for x in xlets(t, "outlets")}
    assert [t for t in (*LAKE_TABLES, *FILE_FOLDERS) if lake(t) not in written] == []


def test_every_xlet_names_something_openmetadata_has(dags):
    """Lake containers, bronze tables that are external tables or that a DAG writes, and source API endpoints."""
    outlets = {x["fqn"] for dag in dags.values() for t in dag.tasks for x in xlets(t, "outlets")}
    containers = {lake(t) for t in (*LAKE_TABLES, *FILE_FOLDERS)}
    tables = {bronze(*split_lake_table(t)) for t in LAKE_TABLES} | {f for f in outlets if f.startswith("f1data_bigquery.")}
    endpoints = {api_endpoint_fqn(s, e.name) for s, es in api_endpoints().items() for e in es}
    known = {CONTAINER: containers, TABLE: tables, API_ENDPOINT: endpoints}
    unknown = [
        (dag_id, t.task_id, x["entity"], x["fqn"])
        for dag_id, dag in dags.items() for t in dag.tasks
        for x in (*xlets(t, "inlets"), *xlets(t, "outlets"))
        if x["fqn"] not in known.get(x["entity"], ())
    ]
    assert unknown == []


def test_checks_draw_no_edges(dags, edges):
    """What a task only looks at (its own outputs so far) never becomes an edge, so no loops."""
    assert [e for e in edges if e[0] == e[1]] == []
    checks_key = "checks"  # include/lineage.py's CHECKS_KEY
    assert [t.task_id for dag in dags.values() for t in dag.tasks
            if any(x["key"] == checks_key for x in xlets(t, "outlets"))] == []


@pytest.mark.parametrize("source, target, dag_id", [
    # Where each lake table comes from: its source API.
    (api_endpoint_fqn("multiviewer", "track_layout"), lake("multiviewer/track_layout"), "multiviewer_track_layout_extract"),
    (api_endpoint_fqn("openf1", "laps"), lake("openf1/laps"), "f1_dim_extract"),
    (api_endpoint_fqn("openf1", "location"), lake("openf1/location"), "f1_fact_extract"),
    (api_endpoint_fqn("jolpica", "results"), lake("jolpica/results"), "jolpica_history_extract"),
    (api_endpoint_fqn("fia", "documents"), lake("fia/documents"), "fia_documents_download"),
    (api_endpoint_fqn("fia", "regulations"), lake("fia/regulations"), "fia_regulations_download"),
    # The PDFs into what's read from them.
    (lake("fia/documents"), lake("fia/decisions"), "fia_decisions"),
    (lake("fia/documents"), lake("fia/document_index"), "fia_document_index"),
    (lake("fia/regulations"), lake("fia/regulation_provisions"), "fia_regulation_provisions"),
    (api_endpoint_fqn("formula1", "race_reports"), lake("formula1/race_reports"), "formula1_race_reports"),
    (lake("formula1/race_reports"), lake("formula1/retirements"), "formula1_retirements"),
    # The track tables: MultiViewer layouts, our drawn ones and outlines, placed on OpenF1 meetings.
    (bronze("multiviewer", "track_layout"), bronze("track", "segments"), "track_segments"),
    (bronze("openf1", "meetings"), bronze("track", "segments"), "track_segments"),
    (bronze("track", "drawn_layout"), bronze("track", "centerline"), "track_segments"),
    (lake("track/outline"), bronze("track", "segments"), "track_segments"),
    (lake("openf1/location"), lake("track/drawn_layout"), "track_drawn_layout"),
    (lake("openf1/location"), lake("track/outline"), "track_outline"),
    (lake("track/outline"), lake("track/pit_lane"), "track_pit_lane"),
    (bronze("openf1", "pit"), lake("track/pit_lane"), "track_pit_lane"),
    (bronze("track", "segments"), lake("track/crossings"), "track_crossings"),
    (lake("openf1/car_data"), lake("track/crossings"), "track_crossings"),
    (lake("openf1/location"), lake("track/placements"), "track_crossings"),
    (lake("track/placements"), lake("track/crossings"), "track_crossings"),
])
def test_expected_edges(edges, source, target, dag_id):
    assert dag_id in edges.get((source, target), set())


def test_each_lake_table_feeds_only_its_own_external_table(edges):
    external = {(s, t) for (s, t), dag_ids in edges.items() if "f1_bigquery_external_tables" in dag_ids}
    assert external == {(lake(t), bronze(*split_lake_table(t))) for t in LAKE_TABLES}


def test_api_endpoints_feed_only_their_own_lake_table(edges):
    from_apis = {(s, t) for s, t in edges if s.split(".", 1)[0].endswith("_api")}
    for source, target in from_apis:
        service, _, endpoint = source.split(".")
        folder = target.rsplit(".", 1)[-1]
        assert folder == f"{service.removesuffix('_api')}/{endpoint}", (source, target)
