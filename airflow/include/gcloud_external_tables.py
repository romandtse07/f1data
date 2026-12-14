"""Create BigQuery external tables over the lake. f1data.external_tables writes the DDL; this runs it."""

import logging

from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook
from airflow.providers.google.cloud.hooks.gcs import GCSHook
from airflow.sdk import Variable

from f1data.external_tables import bigquery_external_table_ddl
from f1data.lake import FILE_NAME, partition_keys

log = logging.getLogger(__name__)


def lake_partition_keys(endpoint: str) -> tuple[str, ...] | None:
    """Partition keys of the endpoint's files in the bucket, read off one data file's path; None if it has none.

    Only part files are looked at, so a folder placeholder or stray object can't decide the layout.
    """
    storage = GCSHook(impersonation_chain=Variable.get("airflow_sa")).get_conn()
    blobs = storage.list_blobs(
        Variable.get("raw_bucket"), prefix=f"{endpoint}/", match_glob=f"{endpoint}/**/{FILE_NAME}", max_results=1
    )
    sample = next(iter(blobs), None)
    return partition_keys(sample.name) if sample else None


def create_external_table(endpoint: str, *, replace: bool = False) -> bool:
    """Create the endpoint's external table if it's missing, or rebuild it with replace.

    The partition columns come from the layout actually in the bucket. Returns False,
    doing nothing, if the endpoint has no files yet: BigQuery can't build a table over nothing.
    """
    keys = lake_partition_keys(endpoint)
    if keys is None:
        log.info("external table %s: no files in the lake yet, skipped", endpoint)
        return False
    sql = bigquery_external_table_ddl(
        endpoint,
        keys,
        project=Variable.get("gcp_project"),
        dataset=Variable.get("bronze_dataset"),
        bucket=Variable.get("raw_bucket"),
        replace=replace,
    )
    BigQueryHook(impersonation_chain=Variable.get("airflow_sa"), use_legacy_sql=False).insert_job(
        configuration={"query": {"query": sql, "useLegacySql": False}},
        project_id=Variable.get("gcp_project"),
        location=Variable.get("bronze_location"),
    )
    log.info("external table %s (%s): %s", endpoint, "/".join(keys), "rebuilt" if replace else "created if missing")
    return True
