"""DDL for external tables: one per lake table, reading its Parquet files in the lake in place.

They all sit in one dataset, BRONZE_DATASET, named <source>__<endpoint>: openf1/laps/... in
the lake is bronze.openf1__laps. infra/terraform/bigquery.tf creates the dataset.

Each destination has one SQL template under f1data/sql/<destination>/, filled in
per table. Nothing here runs the SQL; the caller does:

    keys = f1data.lake.partition_keys("openf1/laps/year=2024/meeting_key=1229/part-0.parquet")  # any one file
    sql = bigquery_external_table_ddl("openf1/laps", keys, project="my-project", bucket="my-bucket")
"""
from collections.abc import Sequence
from importlib.resources import files
from string import Template
from typing import get_args

from f1data import fia, formula1, jolpica, multiviewer, track
from f1data.jolpica.history import ENDPOINTS as JOLPICA_ENDPOINTS
from f1data.lake import lake_table, split_lake_table
from f1data.multiviewer.track_layout import LAYOUT_ENDPOINT
from f1data.openf1 import SOURCE as OPENF1
from f1data.openf1.api import DimEndpoint
from f1data.openf1.extract import FCT_ENDPOINTS
from f1data.track.alignment import ALIGNMENT_ENDPOINT
from f1data.track.crossings import CROSSINGS_ENDPOINT
from f1data.track.drawn_layout import DRAWN_LAYOUT_ENDPOINT
from f1data.track.outline import OUTLINE_ENDPOINT
from f1data.track.pit_lane import PIT_LANE_ENDPOINT
from f1data.track.placements import PLACEMENTS_ENDPOINT

# The one dataset every bronze table is in, external or native.
BRONZE_DATASET = "bronze"
# Every source and the endpoints it holds in the lake.
LAKE_SOURCES: dict[str, tuple[str, ...]] = {
    OPENF1: (*get_args(DimEndpoint), *FCT_ENDPOINTS),
    multiviewer.SOURCE: (LAYOUT_ENDPOINT,),
    track.SOURCE: (DRAWN_LAYOUT_ENDPOINT, OUTLINE_ENDPOINT, PIT_LANE_ENDPOINT, ALIGNMENT_ENDPOINT, PLACEMENTS_ENDPOINT,
                   CROSSINGS_ENDPOINT),
    jolpica.SOURCE: tuple(JOLPICA_ENDPOINTS),
    fia.SOURCE: (fia.PROVISIONS_ENDPOINT, fia.DOCUMENT_INDEX_ENDPOINT, fia.DECISIONS_ENDPOINT),
    formula1.SOURCE: (formula1.RETIREMENTS_ENDPOINT,),
}
# Every lake table, "<source>/<endpoint>"; each gets an external table.
LAKE_TABLES: tuple[str, ...] = tuple(lake_table(s, e) for s, endpoints in LAKE_SOURCES.items() for e in endpoints)
# Folder keys lake_name can write; all are integers.
_PARTITION_KEYS = {"year", "meeting_key", "session_key"}

_SQL = files("f1data") / "sql"


def bronze_table_name(source: str, endpoint: str) -> str:
    """The name of a source's table in BRONZE_DATASET, <source>__<endpoint>: ("openf1", "laps") is openf1__laps."""
    if source not in LAKE_SOURCES:
        raise ValueError(f"unknown source {source!r}; expected one of {list(LAKE_SOURCES)}")
    return f"{source}__{endpoint}"


def bigquery_external_table_ddl(
        table: str,
        partition_keys: Sequence[str],
        *,
        project: str,
        bucket: str,
        replace: bool = False,
    ) -> str:
    """CREATE statement for a lake table's ("openf1/laps") external table, bronze.<source>__<endpoint>.

    partition_keys are the endpoint's folder keys in path order (lake.partition_keys of
    any of its files). They're listed explicitly: meeting_key and session_key are also
    columns inside the files, and left to detect them BigQuery gets their order wrong.

    By default it only creates a missing table (IF NOT EXISTS), so the schema a table
    was created with stays put across runs. replace=True rebuilds it (OR REPLACE) and
    reads the schema from the files again: use it after a deliberate schema change.
    """
    if table not in LAKE_TABLES:
        raise ValueError(f"unknown lake table {table!r}; expected one of {LAKE_TABLES}")
    source, endpoint = split_lake_table(table)
    if not partition_keys or not set(partition_keys) <= _PARTITION_KEYS:
        raise ValueError(f"unexpected partition keys {partition_keys!r}; expected some of {_PARTITION_KEYS}")
    create = "CREATE OR REPLACE EXTERNAL TABLE" if replace else "CREATE EXTERNAL TABLE IF NOT EXISTS"
    template = Template((_SQL / "bigquery" / "external_table.sql").read_text(encoding="utf-8"))
    return template.substitute(
        create=create, project=project, dataset=BRONZE_DATASET, table=bronze_table_name(source, endpoint), bucket=bucket,
        prefix=table,
        partition_columns=", ".join(f"{k} INT64" for k in partition_keys),
    )
