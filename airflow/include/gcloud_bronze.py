"""Read rows back out of the bronze BigQuery dataset (the external tables over the lake)."""

import json

from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook
from airflow.sdk import Variable


def bronze_payloads(table: str) -> list[dict]:
    """Every row's `payload` of a bronze dim table, parsed: the OpenF1 records as pulled."""
    project = Variable.get("gcp_project")
    client = BigQueryHook(impersonation_chain=Variable.get("airflow_sa"), use_legacy_sql=False).get_client(
        project_id=project, location=Variable.get("bronze_location")
    )
    sql = f"SELECT payload FROM `{project}.{Variable.get('bronze_dataset')}.{table}`"
    return [json.loads(row["payload"]) for row in client.query(sql).result()]
