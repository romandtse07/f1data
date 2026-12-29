"""OpenLineage dataset identities, (namespace, name), for the lake and BigQuery, at table level.

Names follow the OpenLineage naming spec: a GCS dataset's namespace is gs://<bucket> and its
name the path in it; a BigQuery table's namespace is BIGQUERY_NAMESPACE and its name
<project>.<dataset>.<table>.

A lake dataset is a lake table ("openf1/laps"), never one of its part files: every object name
collapses to the table it belongs to, so lineage reads table to table. Objects that aren't lake
files (FIA PDFs under "fia/regulations/") collapse to their "<source>/<folder>" the same way.

Bucket and project are the caller's; nothing here runs or reports anything.
"""
from typing import NamedTuple

from f1data.external_tables import BRONZE_DATASET, bronze_table_name
from f1data.lake import lake_table, lake_table_of, split_lake_table

BIGQUERY_NAMESPACE = "bigquery"


class DatasetId(NamedTuple):
    namespace: str
    name: str


def lake_folder(path: str) -> str:
    """The lake table, or "<source>/<folder>", any object name or prefix in the bucket sits under.

    "openf1/laps/year=2024/meeting_key=1229/part-0.parquet", "openf1/laps/" and "openf1/laps"
    all give "openf1/laps"; "fia/regulations/year=2024/x.pdf" gives "fia/regulations".
    """
    try:
        return lake_table_of(path)
    except ValueError:
        pass
    source, endpoint = split_lake_table("/".join(path.strip("/").split("/")[:2]))
    if "=" in source or "=" in endpoint:
        raise ValueError(f"not under a <source>/<folder> in the lake: {path!r}")
    return lake_table(source, endpoint)


def lake_dataset(bucket: str, path: str) -> DatasetId:
    """The lake table (see lake_folder) an object name or prefix in `bucket` belongs to."""
    return DatasetId(f"gs://{bucket}", lake_folder(path))


def bigquery_dataset(project: str, dataset: str, table: str) -> DatasetId:
    """A BigQuery table."""
    return DatasetId(BIGQUERY_NAMESPACE, f"{project}.{dataset}.{table}")


def bronze_table_dataset(project: str, source: str, table: str) -> DatasetId:
    """bronze.<source>__<table>: an external table over the lake or a native one Airflow writes."""
    return bigquery_dataset(project, BRONZE_DATASET, bronze_table_name(source, table))


def external_table_dataset(project: str, table: str) -> DatasetId:
    """The bronze external table a lake table ("openf1/laps") is read through: bronze.openf1__laps."""
    source, endpoint = split_lake_table(table)
    return bronze_table_dataset(project, source, endpoint)
