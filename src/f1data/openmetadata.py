"""OpenMetadata's view of the lake, BigQuery, the source APIs and the DAGs: entity names, the GCS manifest, xlets.

The workflows in openmetadata/ ingest the lake bucket into a storage service named LAKE_SERVICE,
the BigQuery project into a database service named BIGQUERY_SERVICE and the local Airflow into a
pipeline service named PIPELINE_SERVICE; openmetadata/register_apis.py registers the APIs the
extracts read (api_endpoints) as API services. Keep the workflows' serviceName in step with these.
Each lake table ("openf1/laps") becomes a container under its bucket's, as do the folders of
source files (FILE_FOLDERS); each BigQuery table a table under <project>.<dataset>.

Lineage is declared, not reported: each DAG task lists what it reads and writes as OpenMetadata
xlets (`xlet`), and the Airflow connector turns them into table -> DAG -> table edges. Nothing here
sends anything:

    manifest = lake_manifest("my-bucket", lake_partition_keys(object_names))
    ref = Catalog("my-bucket", "my-project").entity(lake_dataset("my-bucket", "openf1/laps"))
    inlet = xlet(ref, key="extract")
"""
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from f1data import fia, formula1, jolpica, multiviewer, openf1
from f1data.external_tables import BRONZE_DATASET, LAKE_TABLES
from f1data.fia import documents as fia_documents, regulations as fia_regulations
from f1data.formula1.race_reports import BASE_URL as FORMULA1_URL, reports_prefix as formula1_reports_prefix
from f1data.jolpica.api import BASE_URL as JOLPICA_URL
from f1data.jolpica.history import ENDPOINTS as JOLPICA_ENDPOINTS
from f1data.lake import lake_table_of, partition_keys
from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId, lake_folder
from f1data.multiviewer.api import HOST as MULTIVIEWER_HOST
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT
from f1data.openf1.api import BASE_URL as OPENF1_URL
from f1data.openf1.extract import DIM_KEYS, FCT_ENDPOINTS

LAKE_SERVICE = "f1data_lake"
BIGQUERY_SERVICE = "f1data_bigquery"
# The dbt project's datasets (google_bigquery_dataset.layer in infra/terraform/bigquery.tf).
SILVER_DATASET = "silver"
GOLD_DATASET = "gold"
# The datasets openmetadata/bigquery.yaml ingests; lineage to others is skipped.
INGESTED_DATASETS = (BRONZE_DATASET, SILVER_DATASET, GOLD_DATASET)
# OpenMetadata's column type for the lake's integer partition folders (INT64 in BigQuery).
PARTITION_DATA_TYPE = "BIGINT"
PIPELINE_SERVICE = "f1data_airflow"
# Folders of source files as published (PDFs, saved pages), not lake tables: one container each.
FILE_FOLDERS: tuple[str, ...] = (
    fia_documents.lake_prefix().strip("/"), fia_regulations.lake_prefix().strip("/"),
    formula1_reports_prefix().strip("/"),
)
# Every source API service holds one collection of this name, with an endpoint per thing pulled.
API_COLLECTION = "endpoints"
TABLE = "table"
CONTAINER = "container"
API_ENDPOINT = "apiEndpoint"


class EntityRef(NamedTuple):
    """An OpenMetadata entity by type ("table", "container") and fully qualified name."""
    type: str
    fqn: str


class ApiEndpoint(NamedTuple):
    """One thing an extract pulls from a source API, and the URL it pulls it from."""
    source: str
    name: str
    url: str


def quote_name(name: str) -> str:
    """One FQN part as OpenMetadata writes it: in double quotes if it holds a dot."""
    if not name or '"' in name:
        raise ValueError(f"not a valid OpenMetadata name: {name!r}")
    return f'"{name}"' if "." in name else name


def build_fqn(*parts: str) -> str:
    return ".".join(quote_name(p) for p in parts)


def lake_container_fqn(bucket: str, table: str, service: str = LAKE_SERVICE) -> str:
    """A lake table's container, under its bucket's: f1data_lake.<bucket>.openf1/laps."""
    return build_fqn(service, bucket, table)


def bigquery_table_fqn(project: str, dataset: str, table: str, service: str = BIGQUERY_SERVICE) -> str:
    return build_fqn(service, project, dataset, table)


def dbt_model_parents(manifest: Mapping, service: str = BIGQUERY_SERVICE) -> dict[str, set[str]]:
    """Each model in a dbt manifest.json and the tables it reads (models, seeds, sources), as FQNs."""
    nodes = {**manifest["nodes"], **manifest["sources"]}

    def fqn(node: Mapping) -> str:
        return bigquery_table_fqn(node["database"], node["schema"], node.get("alias") or node["identifier"], service)

    return {
        fqn(node): {fqn(nodes[parent]) for parent in manifest["parent_map"][unique_id] if parent in nodes}
        for unique_id, node in manifest["nodes"].items() if node["resource_type"] == "model"
    }


def lake_partition_keys(object_names: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Each lake table's partition keys, from the object names in the bucket (paths, no gs://).

    Objects that aren't lake files (FIA PDFs) and tables outside LAKE_TABLES are left out.
    A table whose files disagree on their keys is an error: its manifest entry would be wrong.
    """
    keys: dict[str, tuple[str, ...]] = {}
    for name in object_names:
        try:
            table = lake_table_of(name)
        except ValueError:
            continue
        if table not in LAKE_TABLES:
            continue
        found = partition_keys(name)
        if keys.setdefault(table, found) != found:
            raise ValueError(f"{table}: files partitioned by both {keys[table]} and {found}")
    return keys


def lake_manifest(bucket: str, table_keys: Mapping[str, Sequence[str]]) -> dict:
    """The GCS connector's global manifest (storageMetadataConfigSource) for the lake tables given.

    One parquet entry per table, in LAKE_TABLES order; table_keys maps each to its partition
    keys in path order (lake_partition_keys). The connector reads the columns from a sample file.
    Then one entry per FILE_FOLDERS folder, which the connector makes a single container, no schema.
    """
    unknown = set(table_keys) - set(LAKE_TABLES)
    if unknown:
        raise ValueError(f"unknown lake tables {sorted(unknown)}")
    entries = []
    for table in LAKE_TABLES:
        if table not in table_keys:
            continue
        keys = table_keys[table]
        if not keys:
            raise ValueError(f"{table}: no partition keys; every lake file sits under year=")
        entries.append({
            "containerName": bucket,
            "dataPath": table,
            "structureFormat": "parquet",
            "isPartitioned": True,
            "partitionColumns": [{"name": k, "dataType": PARTITION_DATA_TYPE} for k in keys],
        })
    entries += [{"containerName": bucket, "dataPath": folder} for folder in FILE_FOLDERS]
    return {"entries": entries}


@dataclass(frozen=True)
class Catalog:
    """Where the ingested entities live: resolves f1data.lineage datasets to them."""
    bucket: str
    project: str
    lake_service: str = LAKE_SERVICE
    bigquery_service: str = BIGQUERY_SERVICE

    def entity(self, dataset: DatasetId) -> EntityRef | None:
        """The entity a dataset was ingested as, or None if nothing ingests it."""
        if dataset.namespace == f"gs://{self.bucket}":
            try:
                table = lake_folder(dataset.name)
            except ValueError:
                return None
            if table not in LAKE_TABLES and table not in FILE_FOLDERS:
                return None
            return EntityRef(CONTAINER, lake_container_fqn(self.bucket, table, self.lake_service))
        if dataset.namespace == BIGQUERY_NAMESPACE:
            parts = dataset.name.rsplit(".", 2)
            if len(parts) != 3 or parts[0] != self.project or parts[1] not in INGESTED_DATASETS:
                return None
            return EntityRef(TABLE, bigquery_table_fqn(*parts, service=self.bigquery_service))
        return None


def api_service_name(source: str) -> str:
    """The API service a source's endpoints are registered under: openf1_api."""
    return f"{source}_api"


def api_endpoint_fqn(source: str, endpoint: str) -> str:
    return build_fqn(api_service_name(source), API_COLLECTION, endpoint)


def api_endpoint_ref(source: str, endpoint: str) -> EntityRef:
    """An extract's input: the source API endpoint it pulls (one of api_endpoints)."""
    known = {e.name for e in api_endpoints().get(source, ())}
    if endpoint not in known:
        raise ValueError(f"no {source} API endpoint {endpoint!r}; expected one of {sorted(known)}")
    return EntityRef(API_ENDPOINT, api_endpoint_fqn(source, endpoint))


def api_endpoints() -> dict[str, tuple[ApiEndpoint, ...]]:
    """Every source API endpoint the extracts pull, by source, named as its lake table's endpoint.

    URLs show where it comes from, placeholders as :name segments (OpenMetadata wants a valid URI);
    nothing calls them from here.
    """
    multiviewer_url = f"https://{MULTIVIEWER_HOST}/api/v1/circuits/:circuit_key/:year"
    return {
        openf1.SOURCE: tuple(ApiEndpoint(openf1.SOURCE, e, f"{OPENF1_URL}/v1/{e}") for e in (*DIM_KEYS, *FCT_ENDPOINTS)),
        jolpica.SOURCE: tuple(
            ApiEndpoint(jolpica.SOURCE, e, f"{JOLPICA_URL}/:season/{spec.path}") for e, spec in JOLPICA_ENDPOINTS.items()
        ),
        multiviewer.SOURCE: (ApiEndpoint(multiviewer.SOURCE, LAYOUT_ENDPOINT, multiviewer_url),),
        fia.SOURCE: (
            ApiEndpoint(fia.SOURCE, fia_documents.FOLDER, fia_documents.SEASON_URL),
            ApiEndpoint(fia.SOURCE, fia_regulations.FOLDER, fia_regulations.LIST_URL),
        ),
        formula1.SOURCE: (ApiEndpoint(formula1.SOURCE, formula1.REPORTS_FOLDER, f"{FORMULA1_URL}/en/latest/article/:slug"),),
    }


def xlet(ref: EntityRef, key: str) -> dict[str, str]:
    """One Airflow inlet or outlet in the shape OpenMetadata's Airflow connector reads.

    The connector joins every inlet to every outlet with the same key across a DAG's tasks, the
    DAG on each edge; an inlet whose key no outlet has draws nothing.
    """
    if not key:
        raise ValueError("an xlet needs a key")
    return {"entity": ref.type, "fqn": ref.fqn, "key": key}
