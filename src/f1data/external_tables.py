"""DDL for external tables: one per endpoint, reading its Parquet files in the lake in place.

Each destination has one SQL template under f1data/sql/<destination>/, filled in
per endpoint. Nothing here runs the SQL; the caller does:

    keys = f1data.lake.partition_keys("laps/year=2024/meeting_key=1229/part-0.parquet")  # any one file of the endpoint
    sql = bigquery_external_table_ddl("laps", keys, project="my-project", dataset="airflow_bronze", bucket="my-bucket")
"""
from collections.abc import Sequence
from importlib.resources import files
from string import Template
from typing import get_args

from f1data.extract import FCT_ENDPOINTS
from f1data.f1_api import DimEndpoint
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT

# Every endpoint the lake holds (OpenF1's, then other sources'); each gets an external table of the same name.
LAKE_ENDPOINTS: tuple[str, ...] = (*get_args(DimEndpoint), *FCT_ENDPOINTS, LAYOUT_ENDPOINT)
# Folder keys lake_name can write; all are integers.
_PARTITION_KEYS = {"year", "meeting_key", "session_key"}

_SQL = files("f1data") / "sql"


def bigquery_external_table_ddl(
        endpoint: str,
        partition_keys: Sequence[str],
        *,
        project: str,
        dataset: str,
        bucket: str,
        replace: bool = False,
    ) -> str:
    """CREATE statement for the endpoint's BigQuery external table.

    partition_keys are the endpoint's folder keys in path order (lake.partition_keys of
    any of its files). They're listed explicitly: meeting_key and session_key are also
    columns inside the files, and left to detect them BigQuery gets their order wrong.

    By default it only creates a missing table (IF NOT EXISTS), so the schema a table
    was created with stays put across runs. replace=True rebuilds it (OR REPLACE) and
    reads the schema from the files again: use it after a deliberate schema change.
    """
    if endpoint not in LAKE_ENDPOINTS:
        raise ValueError(f"unknown endpoint {endpoint!r}; expected one of {LAKE_ENDPOINTS}")
    if not partition_keys or not set(partition_keys) <= _PARTITION_KEYS:
        raise ValueError(f"unexpected partition keys {partition_keys!r}; expected some of {_PARTITION_KEYS}")
    create = "CREATE OR REPLACE EXTERNAL TABLE" if replace else "CREATE EXTERNAL TABLE IF NOT EXISTS"
    template = Template((_SQL / "bigquery" / "external_table.sql").read_text(encoding="utf-8"))
    return template.substitute(
        create=create, project=project, dataset=dataset, table=endpoint, bucket=bucket,
        partition_columns=", ".join(f"{k} INT64" for k in partition_keys),
    )
