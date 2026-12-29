"""Read rows out of the bronze BigQuery dataset, and write the few native tables Airflow computes there.

Bronze is mostly external tables over the lake. A native table here is one Airflow derives
from those (e.g. bronze.track__segments) and replaces whole on each run.
Each read or write reports its table as the task's lineage (include.lineage). The project is
read before the job, so nothing after it (a Variable lookup can fail) can fail a step that's done.
Only runs the jobs; what the values mean (e.g. f1data.openf1.extract.dim_records for payloads) is f1data's.
"""

import io
import logging

import pyarrow as pa
import pyarrow.parquet as pq
from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook
from airflow.sdk import Variable
from google.cloud import bigquery
from include.lineage import report_input, report_output

from f1data.external_tables import BRONZE_DATASET, bronze_table_name
from f1data.lineage import bronze_table_dataset

log = logging.getLogger(__name__)


def _client() -> bigquery.Client:
    return BigQueryHook(use_legacy_sql=False).get_client(
        project_id=Variable.get("gcp_project"), location=Variable.get("bronze_location")
    )


def _table_id(project: str, source: str, table: str) -> str:
    return f"{project}.{BRONZE_DATASET}.{bronze_table_name(source, table)}"


def bronze_rows(source: str, table: str, columns: list[str]) -> list[dict]:
    """Every row of a bronze table, bronze.<source>__<table>, as dicts of these columns."""
    project = Variable.get("gcp_project")
    sql = f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM `{_table_id(project, source, table)}`"
    rows = [dict(row.items()) for row in _client().query(sql).result()]
    report_input(bronze_table_dataset, project, source, table)
    return rows


def bronze_table(source: str, table: str, columns: list[str], **equals: int | str) -> pa.Table:
    """Rows of a bronze table where each `equals` column has its value, as an Arrow table of these columns."""
    project = Variable.get("gcp_project")
    where = " AND ".join(f"`{c}` = @{c}" for c in equals) or "TRUE"
    sql = f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM `{_table_id(project, source, table)}` WHERE {where}"
    params = [
        bigquery.ScalarQueryParameter(c, "INT64" if isinstance(v, int) else "STRING", v) for c, v in equals.items()
    ]
    job = _client().query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
    rows = job.result().to_arrow(create_bqstorage_client=False)
    report_input(bronze_table_dataset, project, source, table)
    return rows


def bronze_column(source: str, table: str, column: str) -> list:
    """Every row's value of one column of a bronze table, bronze.<source>__<table>."""
    return [row[column] for row in bronze_rows(source, table, [column])]


def replace_bronze_table(source: str, table: str, rows: pa.Table) -> int:
    """Replace native table bronze.<source>__<table> with these rows, schema included; return the row count.

    One load job with WRITE_TRUNCATE: readers see the old table or the new one, never a mix.
    """
    project = Variable.get("gcp_project")
    table_id = _table_id(project, source, table)
    buffer = io.BytesIO()
    pq.write_table(rows, buffer)
    buffer.seek(0)
    config = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.PARQUET,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    )
    job = _client().load_table_from_file(
        buffer, table_id, job_config=config, location=Variable.get("bronze_location")
    )
    job.result()
    report_output(bronze_table_dataset, project, source, table)
    log.info("replaced %s with %s rows", table_id, f"{job.output_rows:,}")
    return job.output_rows
