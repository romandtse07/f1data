import json

import pytest

from f1data.external_tables import BRONZE_DATASET, LAKE_TABLES, bronze_table_name
from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId
from f1data.openmetadata import (
    BIGQUERY_SERVICE,
    CONTAINER,
    LAKE_SERVICE,
    PARTITION_DATA_TYPE,
    SILVER_DATASET,
    TABLE,
    Catalog,
    Edge,
    EntityRef,
    build_fqn,
    lake_manifest,
    lake_partition_keys,
    lineage_edges,
    lineage_request,
    quote_name,
    read_events,
)

CATALOG = Catalog("bkt", "proj")
LAKE = "gs://bkt"
LAPS = bronze_table_name("openf1", "laps")
BRONZE_LAPS = f"proj.{BRONZE_DATASET}.{LAPS}"


def event(inputs, outputs, *, kind="COMPLETE", job="f1_openf1.extract"):
    return {
        "eventType": kind,
        "job": {"namespace": "f1data", "name": job},
        "inputs": [{"namespace": ns, "name": n} for ns, n in inputs],
        "outputs": [{"namespace": ns, "name": n} for ns, n in outputs],
    }


def container(table):
    return EntityRef(CONTAINER, f"{LAKE_SERVICE}.bkt.{table}")


def table(dataset, name):
    return EntityRef(TABLE, f"{BIGQUERY_SERVICE}.proj.{dataset}.{name}")


def test_quote_name_quotes_only_dotted_names():
    assert quote_name("openf1/laps") == "openf1/laps"
    assert quote_name("my.bucket") == '"my.bucket"'
    assert build_fqn("svc", "my.bucket", "openf1/laps") == 'svc."my.bucket".openf1/laps'


@pytest.mark.parametrize("name", ["", 'a"b'])
def test_quote_name_refuses_invalid_names(name):
    with pytest.raises(ValueError):
        quote_name(name)


def test_partition_keys_per_table_from_a_listing():
    names = [
        "openf1/laps/year=2024/session_key=9472/part-0.parquet",
        "openf1/laps/year=2024/session_key=9480/part-0.parquet",
        "openf1/drivers/year=2024/meeting_key=1229/part-0.parquet",
        "fia/regulation_provisions/year=2024/sporting.parquet",
        "fia/regulations/year=2024/sporting.pdf",  # not a lake file
        "openmetadata.json",
    ]
    assert lake_partition_keys(names) == {
        "openf1/laps": ("year", "session_key"),
        "openf1/drivers": ("year", "meeting_key"),
        "fia/regulation_provisions": ("year",),
    }


def test_partition_keys_skip_tables_outside_the_lake_tables():
    assert lake_partition_keys(["openf1/not_an_endpoint/year=2024/part-0.parquet"]) == {}


def test_partition_keys_refuse_a_table_with_two_layouts():
    names = [
        "openf1/laps/year=2024/session_key=9472/part-0.parquet",
        "openf1/laps/year=2024/part-0.parquet",
    ]
    with pytest.raises(ValueError, match="openf1/laps"):
        lake_partition_keys(names)


def test_manifest_has_one_parquet_entry_per_table_in_lake_table_order():
    manifest = lake_manifest("bkt", {"openf1/laps": ("year", "session_key"), "fia/regulation_provisions": ("year",)})
    entries = manifest["entries"]
    assert [e["dataPath"] for e in entries] == [t for t in LAKE_TABLES if t in ("openf1/laps", "fia/regulation_provisions")]
    laps = next(e for e in entries if e["dataPath"] == "openf1/laps")
    assert laps == {
        "containerName": "bkt",
        "dataPath": "openf1/laps",
        "structureFormat": "parquet",
        "isPartitioned": True,
        "partitionColumns": [
            {"name": "year", "dataType": PARTITION_DATA_TYPE},
            {"name": "session_key", "dataType": PARTITION_DATA_TYPE},
        ],
    }
    json.dumps(manifest)  # what the connector reads


def test_manifest_refuses_unknown_tables_and_missing_keys():
    with pytest.raises(ValueError, match="unknown"):
        lake_manifest("bkt", {"openf1/nope": ("year",)})
    with pytest.raises(ValueError, match="no partition keys"):
        lake_manifest("bkt", {"openf1/laps": ()})


@pytest.mark.parametrize(("dataset", "expected"), [
    (DatasetId(LAKE, "openf1/laps"), container("openf1/laps")),
    (DatasetId(LAKE, "openf1/laps/year=2024/session_key=1/part-0.parquet"), container("openf1/laps")),
    (DatasetId(BIGQUERY_NAMESPACE, BRONZE_LAPS), table(BRONZE_DATASET, LAPS)),
    (DatasetId(BIGQUERY_NAMESPACE, f"proj.{BRONZE_DATASET}.{bronze_table_name('track', 'crossings')}"),
     table(BRONZE_DATASET, bronze_table_name("track", "crossings"))),
    (DatasetId(BIGQUERY_NAMESPACE, f"proj.{SILVER_DATASET}.strategy__stints"), table(SILVER_DATASET, "strategy__stints")),
    (DatasetId(BIGQUERY_NAMESPACE, f"proj.{SILVER_DATASET}.stg_openf1__laps"), table(SILVER_DATASET, "stg_openf1__laps")),
])
def test_catalog_resolves_ingested_datasets(dataset, expected):
    assert CATALOG.entity(dataset) == expected


@pytest.mark.parametrize("dataset", [
    DatasetId(LAKE, "fia/regulations"),  # PDFs: no manifest entry
    DatasetId("gs://other", "openf1/laps"),
    DatasetId(BIGQUERY_NAMESPACE, f"other.{BRONZE_DATASET}.{LAPS}"),
    DatasetId(BIGQUERY_NAMESPACE, "proj.scratch.laps"),
    DatasetId(BIGQUERY_NAMESPACE, "proj.bronze_openf1.laps"),  # the layout before one dataset per layer
    DatasetId(BIGQUERY_NAMESPACE, "laps"),
    DatasetId("postgres://db", "public.x"),
])
def test_catalog_leaves_out_what_isnt_ingested(dataset):
    assert CATALOG.entity(dataset) is None


def test_catalog_uses_its_service_names():
    catalog = Catalog("bkt", "proj", lake_service="lake", bigquery_service="bq")
    assert catalog.entity(DatasetId(LAKE, "openf1/laps")) == EntityRef(CONTAINER, "lake.bkt.openf1/laps")
    assert catalog.entity(DatasetId(BIGQUERY_NAMESPACE, BRONZE_LAPS)).fqn == f"bq.{BRONZE_LAPS}"


def test_edges_join_every_input_to_every_output_of_complete_events():
    events = [
        event([(LAKE, "openf1/laps")], [(BIGQUERY_NAMESPACE, BRONZE_LAPS)], kind="START"),
        event(
            [(LAKE, "openf1/laps"), (LAKE, "openf1/drivers")],
            [(BIGQUERY_NAMESPACE, BRONZE_LAPS)],
            job="f1_bigquery_external_tables.create",
        ),
    ]
    edges, skipped = lineage_edges(events, CATALOG)
    assert edges == [
        Edge(container("openf1/laps"), table(BRONZE_DATASET, LAPS), ("f1data/f1_bigquery_external_tables.create",)),
        Edge(container("openf1/drivers"), table(BRONZE_DATASET, LAPS), ("f1data/f1_bigquery_external_tables.create",)),
    ]
    assert skipped == set()


def test_edges_are_kept_once_with_every_job_that_reported_them():
    pair = ([(LAKE, "openf1/laps/year=2024/session_key=1/part-0.parquet")], [(BIGQUERY_NAMESPACE, BRONZE_LAPS)])
    edges, _ = lineage_edges([event(*pair, job="b"), event(*pair, job="a"), event(*pair, job="a")], CATALOG)
    assert len(edges) == 1
    assert edges[0].jobs == ("f1data/a", "f1data/b")


def test_edges_skip_unresolved_datasets_and_report_them():
    pdfs = DatasetId(LAKE, "fia/regulations")
    events = [event([(LAKE, "fia/regulations")], [(LAKE, "fia/regulation_provisions")])]
    edges, skipped = lineage_edges(events, CATALOG)
    assert edges == []
    assert skipped == {pdfs}


def test_edges_drop_self_loops_and_events_without_datasets():
    events = [
        event([(LAKE, "openf1/laps")], [(LAKE, "openf1/laps/year=2024/part-0.parquet")]),
        {"eventType": "COMPLETE", "job": {"namespace": "f1data", "name": "noop"}},
    ]
    assert lineage_edges(events, CATALOG) == ([], set())


def test_read_events_skips_blank_lines():
    lines = [json.dumps({"eventType": "START"}) + "\n", "\n", json.dumps({"eventType": "COMPLETE"})]
    assert [e["eventType"] for e in read_events(lines)] == ["START", "COMPLETE"]


def test_lineage_request_body():
    edge = Edge(container("openf1/laps"), table(BRONZE_DATASET, LAPS), ("f1data/a", "f1data/b"))
    assert lineage_request(edge, "c-id", "t-id") == {
        "edge": {
            "fromEntity": {"id": "c-id", "type": "container"},
            "toEntity": {"id": "t-id", "type": "table"},
            "lineageDetails": {"source": "OpenLineage", "description": "Reported by f1data/a, f1data/b"},
        },
    }
