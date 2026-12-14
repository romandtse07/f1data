"""Read rows back out of the bronze BigQuery dataset (the external tables over the lake).

Only runs the query; what the values mean (e.g. f1data.extract.dim_records for payloads) is f1data's.
"""

from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook
from airflow.sdk import Variable


def bronze_column(table: str, column: str) -> list:
    """Every row's value of one column of a bronze table."""
    project = Variable.get("gcp_project")
    client = BigQueryHook(impersonation_chain=Variable.get("airflow_sa"), use_legacy_sql=False).get_client(
        project_id=project, location=Variable.get("bronze_location")
    )
    sql = f"SELECT `{column}` FROM `{project}.{Variable.get('bronze_dataset')}.{table}`"
    return [row[column] for row in client.query(sql).result()]
