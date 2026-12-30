import pytest

from f1data.external_tables import BRONZE_DATASET, LAKE_TABLES, bronze_table_name
from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId
from f1data.openmetadata import (
    BIGQUERY_SERVICE,
    CONTAINER,
    GOLD_DATASET,
    LAKE_SERVICE,
    PARTITION_DATA_TYPE,
    SILVER_DATASET,
    TABLE,
    FILE_FOLDERS,
    Catalog,
    EntityRef,
    api_endpoint_fqn,
    api_endpoint_ref,
    api_endpoints,
    build_fqn,
    lake_manifest,
    lake_partition_keys,
    quote_name,
    xlet,
)

CATALOG = Catalog("bkt", "proj")
LAKE = "gs://bkt"
LAPS = bronze_table_name("openf1", "laps")
BRONZE_LAPS = f"proj.{BRONZE_DATASET}.{LAPS}"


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
    entries = [e for e in manifest["entries"] if "structureFormat" in e]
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
    import json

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
    (DatasetId(BIGQUERY_NAMESPACE, f"proj.{GOLD_DATASET}.fact_segments"), table(GOLD_DATASET, "fact_segments")),
])
def test_catalog_resolves_ingested_datasets(dataset, expected):
    assert CATALOG.entity(dataset) == expected


@pytest.mark.parametrize("dataset", [
    DatasetId(LAKE, "fia/other_files"),  # neither a lake table nor a FILE_FOLDERS folder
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


def test_manifest_ends_with_one_container_per_file_folder():
    entries = lake_manifest("bkt", {"openf1/laps": ("year",)})["entries"]
    assert entries[-len(FILE_FOLDERS):] == [{"containerName": "bkt", "dataPath": f} for f in FILE_FOLDERS]
    assert FILE_FOLDERS == ("fia/documents", "fia/regulations", "formula1/race_reports")


def test_catalog_resolves_the_file_folders():
    assert CATALOG.entity(DatasetId(LAKE, "fia/documents/year=2026/x.pdf")) == container("fia/documents")


def test_api_endpoints_cover_every_source_lake_table():
    """Each extract's input: every lake table of a source we pull from has its API endpoint."""
    endpoints = api_endpoints()
    for source in ("openf1", "jolpica", "multiviewer"):
        names = {e.name for e in endpoints[source]}
        assert {t.split("/")[1] for t in LAKE_TABLES if t.startswith(source + "/")} <= names
    assert {f"{s}/{e.name}" for s in ("fia", "formula1") for e in endpoints[s]} == set(FILE_FOLDERS)


def test_api_endpoint_names():
    assert api_endpoint_fqn("openf1", "laps") == "openf1_api.endpoints.laps"
    assert api_endpoint_ref("openf1", "laps") == EntityRef("apiEndpoint", "openf1_api.endpoints.laps")
    with pytest.raises(ValueError):
        api_endpoint_ref("openf1", "not_an_endpoint")


def test_xlet_is_the_shape_the_airflow_connector_reads():
    assert xlet(container("openf1/laps"), "k") == {"entity": "container", "fqn": "f1data_lake.bkt.openf1/laps", "key": "k"}
    with pytest.raises(ValueError):
        xlet(container("openf1/laps"), "")


def test_dbt_model_parents_names_models_seeds_and_sources_but_not_tests():
    from f1data.openmetadata import dbt_model_parents

    def node(kind, schema, **names):
        return {"resource_type": kind, "database": "proj", "schema": schema, **names}

    manifest = {
        "nodes": {"model.a": node("model", "silver", alias="d__a", name="a"),
                  "seed.s": node("seed", "silver", alias="d__s", name="s"),
                  "test.t": node("test", "silver", alias="t", name="t")},
        "sources": {"source.x": node("source", "bronze", identifier="x__y", name="y")},
        "parent_map": {"model.a": ["seed.s", "source.x"], "seed.s": [], "test.t": ["model.a"], "source.x": []},
    }
    assert dbt_model_parents(manifest) == {
        "f1data_bigquery.proj.silver.d__a": {"f1data_bigquery.proj.silver.d__s", "f1data_bigquery.proj.bronze.x__y"}}
