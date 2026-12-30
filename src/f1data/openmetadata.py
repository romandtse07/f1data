"""OpenMetadata's view of the lake and BigQuery: entity names, the GCS container manifest, lineage.

The workflows in openmetadata/ ingest the lake bucket into a storage service named LAKE_SERVICE
and the BigQuery project into a database service named BIGQUERY_SERVICE; keep their
serviceName in step with these. Each lake table ("openf1/laps") becomes a container under its
bucket's, each BigQuery table a table under <project>.<dataset> (bronze.openf1__laps).

lake_manifest builds the GCS connector's global manifest (one parquet entry per lake table, with
its partition keys); lineage_edges turns OpenLineage events, whose dataset names come from
f1data.lineage, into edges between those entities. Nothing here sends anything:

    keys = lake_partition_keys(object_names)          # any listing of the bucket
    manifest = lake_manifest("my-bucket", keys)
    edges, skipped = lineage_edges(read_events(lines), Catalog("my-bucket", "my-project"))
"""
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from f1data.external_tables import BRONZE_DATASET, LAKE_TABLES
from f1data.lake import lake_table_of, partition_keys
from f1data.lineage import BIGQUERY_NAMESPACE, DatasetId, lake_folder

LAKE_SERVICE = "f1data_lake"
BIGQUERY_SERVICE = "f1data_bigquery"
# The dbt project's one dataset (google_bigquery_dataset.layer in infra/terraform/bigquery.tf).
SILVER_DATASET = "silver"
# The datasets openmetadata/bigquery.yaml ingests; lineage to others is skipped.
INGESTED_DATASETS = (BRONZE_DATASET, SILVER_DATASET)
# OpenMetadata's column type for the lake's integer partition folders (INT64 in BigQuery).
PARTITION_DATA_TYPE = "BIGINT"
LINEAGE_SOURCE = "OpenLineage"
TABLE = "table"
CONTAINER = "container"


class EntityRef(NamedTuple):
    """An OpenMetadata entity by type ("table", "container") and fully qualified name."""
    type: str
    fqn: str


class Edge(NamedTuple):
    source: EntityRef
    target: EntityRef
    jobs: tuple[str, ...]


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
            if table not in LAKE_TABLES:
                return None
            return EntityRef(CONTAINER, lake_container_fqn(self.bucket, table, self.lake_service))
        if dataset.namespace == BIGQUERY_NAMESPACE:
            parts = dataset.name.rsplit(".", 2)
            if len(parts) != 3 or parts[0] != self.project or parts[1] not in INGESTED_DATASETS:
                return None
            return EntityRef(TABLE, bigquery_table_fqn(*parts, service=self.bigquery_service))
        return None


def read_events(lines: Iterable[str]) -> Iterator[dict]:
    """OpenLineage events from JSON lines (the Airflow transport's file); blank lines skipped."""
    for line in lines:
        if line.strip():
            yield json.loads(line)


def lineage_edges(events: Iterable[Mapping], catalog: Catalog) -> tuple[list[Edge], set[DatasetId]]:
    """Every input-to-output edge of the COMPLETE events, once each, and the datasets left out.

    An edge lists every job (OpenLineage "<namespace>/<name>") that reported it. A dataset the
    catalog can't resolve is skipped, with its edges, and returned so the caller can report it.
    """
    jobs: dict[tuple[EntityRef, EntityRef], set[str]] = {}
    skipped: set[DatasetId] = set()

    def resolve(datasets) -> list[EntityRef]:
        refs = []
        for d in datasets or ():
            dataset = DatasetId(d["namespace"], d["name"])
            ref = catalog.entity(dataset)
            if ref is None:
                skipped.add(dataset)
            elif ref not in refs:
                refs.append(ref)
        return refs

    for event in events:
        if event.get("eventType") != "COMPLETE":
            continue
        job = event.get("job", {})
        job_name = f"{job.get('namespace', '')}/{job.get('name', '')}"
        inputs, outputs = resolve(event.get("inputs")), resolve(event.get("outputs"))
        for source in inputs:
            for target in outputs:
                if source != target:
                    jobs.setdefault((source, target), set()).add(job_name)
    return [Edge(s, t, tuple(sorted(j))) for (s, t), j in jobs.items()], skipped


def lineage_request(edge: Edge, source_id: str, target_id: str) -> dict:
    """The body of OpenMetadata's PUT /v1/lineage for an edge, given its two entities' ids."""
    return {
        "edge": {
            "fromEntity": {"id": source_id, "type": edge.source.type},
            "toEntity": {"id": target_id, "type": edge.target.type},
            "lineageDetails": {
                "source": LINEAGE_SOURCE,
                "description": "Reported by " + ", ".join(edge.jobs),
            },
        },
    }



# --- An ontology as a native OpenMetadata ontology --------------------------------------------

BINDING_COLUMNS = ("concept", "table", "property", "column")


class OntologyHeader(NamedTuple):
    iri: str  # the owl:Ontology's IRI
    label: str | None
    namespace: str  # where its classes' IRIs live, which may differ from `iri`


def ontology_header(graph) -> OntologyHeader:
    """The one owl:Ontology a Turtle file declares, and the namespace its classes share."""
    from rdflib import OWL, RDF, RDFS, URIRef

    ontologies = [o for o in graph.subjects(RDF.type, OWL.Ontology) if isinstance(o, URIRef)]
    if len(ontologies) != 1:
        raise ValueError(f"expected one owl:Ontology, found {len(ontologies)}")
    namespaces = {str(c).rsplit("#", 1)[0] + "#" if "#" in str(c) else str(c).rsplit("/", 1)[0] + "/"
                  for c in graph.subjects(RDF.type, OWL.Class) if isinstance(c, URIRef)}
    if len(namespaces) != 1:
        raise ValueError(f"expected the classes in one namespace, found {sorted(namespaces)}")
    label = graph.value(ontologies[0], RDFS.label)
    return OntologyHeader(str(ontologies[0]), str(label) if label is not None else None, namespaces.pop())


def ontology_request(name: str, header: OntologyHeader, description: str) -> dict:
    """The body of OpenMetadata's POST /v1/ontologies."""
    body = {"name": name, "iri": header.iri, "namespace": header.namespace, "description": description}
    if header.label:
        body["displayName"] = header.label
    return body


class ConceptBinding(NamedTuple):
    concept: str  # the concept's local name
    table: str  # <dataset>.<table>, as bindings files write it
    columns: tuple[tuple[str, str], ...]  # (property local name, column), in file order


def read_bindings(rows: Iterable[Mapping[str, str]]) -> list[ConceptBinding]:
    """One binding per concept and table from rows with BINDING_COLUMNS. A row without a column
    binds the table alone; a column always comes with the property of its concept it holds."""
    grouped: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for row in rows:
        missing = [c for c in BINDING_COLUMNS if c not in row]
        if missing:
            raise ValueError(f"bindings row lacks {missing}: {dict(row)}")
        concept, table, prop, column = ((row[c] or "").strip() for c in BINDING_COLUMNS)  # short rows: None
        if not concept or table.count(".") != 1:
            raise ValueError(f"bindings row needs a concept and a <dataset>.<table>: {dict(row)}")
        if bool(prop) != bool(column):
            raise ValueError(f"a column needs its property and a property its column: {dict(row)}")
        columns = grouped.setdefault((concept, table), [])
        if column:
            columns.append((prop, column))
    return [ConceptBinding(c, t, tuple(cols)) for (c, t), cols in grouped.items()]


def binding_request(table_id: str, columns: Sequence[tuple[str, str]], revision: int) -> dict:
    """The body of OpenMetadata's PUT /v1/ontologyConcepts/{id}/bindings: `columns` pairs a
    property id with a column name."""
    asset: dict = {"assetType": TABLE, "assetId": table_id}
    if columns:
        asset["columns"] = [{"propertyId": prop, "columnPath": [column]} for prop, column in columns]
    return {"expectedRevision": revision, "asset": asset}
