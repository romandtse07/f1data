"""Create BigQuery external tables over the lake. f1data.external_tables writes the DDL; this runs it.

Lineage (include.lineage): the lake table in, its bronze external table out.
"""

import logging

from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook
from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Variable
from include.lineage import report_input, report_output

from f1data.external_tables import bigquery_external_table_ddl
from f1data.lake import partition_keys
from f1data.lineage import external_table_dataset, lake_dataset

log = logging.getLogger(__name__)


def lake_partition_keys(table: str) -> tuple[str, ...] | None:
    """Partition keys of a lake table's files in the bucket, read off one data file's path; None if it has none.

    Only Parquet files are looked at, so a folder placeholder or stray object can't decide the layout.
    """
    storage = GCSHook().get_conn()
    bucket = Variable.get("raw_bucket")
    blobs = storage.list_blobs(bucket, prefix=f"{table}/", match_glob=f"{table}/year=*/**/*.parquet", max_results=1)
    sample = next(iter(blobs), None)
    report_input(lake_dataset, bucket, table)
    return partition_keys(sample.name) if sample else None


def create_external_table(table: str, *, replace: bool = False) -> bool:
    """Create a lake table's ("openf1/laps") external table if it's missing, or rebuild it with replace.

    The partition columns come from the layout actually in the bucket. Returns False,
    doing nothing, if the table has no files yet: BigQuery can't build a table over nothing.
    """
    keys = lake_partition_keys(table)
    if keys is None:
        log.info("external table %s: no files in the lake yet, skipped", table)
        return False
    # Read before the job: nothing after it may fail a table that's made.
    project = Variable.get("gcp_project")
    sql = bigquery_external_table_ddl(
        table,
        keys,
        project=project,
        bucket=Variable.get("raw_bucket"),
        replace=replace,
    )
    BigQueryHook(use_legacy_sql=False).insert_job(
        configuration={"query": {"query": sql, "useLegacySql": False}},
        project_id=project,
        location=Variable.get("bronze_location"),
    )
    report_output(external_table_dataset, project, table)
    log.info("external table %s (%s): %s", table, "/".join(keys), "rebuilt" if replace else "created if missing")
    return True
