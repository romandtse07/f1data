"""Read rows out of the bronze BigQuery datasets, and write the few native tables Airflow computes there.

Bronze is mostly external tables over the lake. A native table here is one Airflow derives
from those (e.g. bronze_multiviewer.track_segments) and replaces whole on each run.
Only runs the jobs; what the values mean (e.g. f1data.openf1.extract.dim_records for payloads) is f1data's.
"""

import io
import logging

import pyarrow as pa
import pyarrow.parquet as pq
from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook
from airflow.sdk import Variable
from google.cloud import bigquery

from f1data.external_tables import bronze_dataset

log = logging.getLogger(__name__)


def _client() -> bigquery.Client:
    return BigQueryHook(impersonation_chain=Variable.get("airflow_sa"), use_legacy_sql=False).get_client(
        project_id=Variable.get("gcp_project"), location=Variable.get("bronze_location")
    )


def _table_id(source: str, table: str) -> str:
    return f"{Variable.get('gcp_project')}.{bronze_dataset(source)}.{table}"


def bronze_rows(source: str, table: str, columns: list[str]) -> list[dict]:
    """Every row of a bronze table, bronze_<source>.<table>, as dicts of these columns."""
    sql = f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM `{_table_id(source, table)}`"
    return [dict(row.items()) for row in _client().query(sql).result()]


def bronze_table(source: str, table: str, columns: list[str], **equals: int | str) -> pa.Table:
    """Rows of a bronze table where each `equals` column has its value, as an Arrow table of these columns."""
    where = " AND ".join(f"`{c}` = @{c}" for c in equals) or "TRUE"
    sql = f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM `{_table_id(source, table)}` WHERE {where}"
    params = [
        bigquery.ScalarQueryParameter(c, "INT64" if isinstance(v, int) else "STRING", v) for c, v in equals.items()
    ]
    job = _client().query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
    return job.result().to_arrow(create_bqstorage_client=False)


def bronze_column(source: str, table: str, column: str) -> list:
    """Every row's value of one column of a bronze table, bronze_<source>.<table>."""
    return [row[column] for row in bronze_rows(source, table, [column])]


def replace_bronze_table(source: str, table: str, rows: pa.Table) -> int:
    """Replace native table bronze_<source>.<table> with these rows, schema included; return the row count.

    One load job with WRITE_TRUNCATE: readers see the old table or the new one, never a mix.
    """
    buffer = io.BytesIO()
    pq.write_table(rows, buffer)
    buffer.seek(0)
    config = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.PARQUET,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    )
    job = _client().load_table_from_file(
        buffer, _table_id(source, table), job_config=config, location=Variable.get("bronze_location")
    )
    job.result()
    log.info("replaced %s with %s rows", _table_id(source, table), f"{job.output_rows:,}")
    return job.output_rows
