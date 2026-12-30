"""DAGs reach GCS and BigQuery only through the include helpers that report lineage.

A DAG or helper that opened its own storage or BigQuery client would move data with no lineage
event, and nothing else would notice. Static: reads the source, imports nothing.
"""

import ast
from pathlib import Path

import pytest

AIRFLOW_DIR = Path(__file__).parents[1] / "airflow"
# The helpers that wrap the clients and report every input and output (include/lineage.py).
REPORTING = {"gcloud_lake.py", "gcloud_bronze.py", "gcloud_external_tables.py", "lineage.py"}
FORBIDDEN_MODULES = (
    "google.cloud.storage",
    "google.cloud.bigquery",
    "airflow.providers.google.cloud.hooks.bigquery",
    "airflow.providers.google.cloud.operators",
    "airflow.providers.google.cloud.transfers",
)
# GCSHook only for credentials (decisions.py signs its Vertex AI calls with them), never objects.
GCS_HOOK_ALLOWED = {"get_credentials"}


def _forbidden(module: str) -> bool:
    return any(module == m or module.startswith(m + ".") for m in FORBIDDEN_MODULES)


def violations(source: str) -> list[str]:
    """Each direct client use in a module's source, as 'line N: what'."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [f"line {node.lineno}: import {a.name}" for a in node.names if _forbidden(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            if any(_forbidden(n) for n in names):
                found.append(f"line {node.lineno}: from {node.module} import {', '.join(a.name for a in node.names)}")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Name) and func.id == "GCSHook" and node.attr not in GCS_HOOK_ALLOWED:
                found.append(f"line {node.lineno}: GCSHook().{node.attr}")
    return found


def _modules():
    for folder in ("dags", "include"):
        for path in sorted((AIRFLOW_DIR / folder).rglob("*.py")):
            if not (folder == "include" and path.name in REPORTING):
                yield path


@pytest.mark.parametrize("path", list(_modules()), ids=lambda p: p.relative_to(AIRFLOW_DIR).as_posix())
def test_gcs_and_bigquery_go_through_the_reporting_helpers(path):
    assert violations(path.read_text(encoding="utf-8")) == [], (
        "use include.gcloud_lake / gcloud_bronze / gcloud_external_tables, which report lineage")


@pytest.mark.parametrize("source", [
    "from google.cloud import storage",
    "from google.cloud import bigquery",
    "import google.cloud.storage",
    "from google.cloud.bigquery import Client",
    "from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook",
    "from airflow.providers.google.cloud.transfers.gcs_to_bigquery import GCSToBigQueryOperator",
    "from airflow.providers.google.cloud.operators.bigquery import BigQueryInsertJobOperator",
    "GCSHook().get_conn()",
    "GCSHook(gcp_conn_id='x').upload('b', 'o', 'f')",
])
def test_guard_catches_direct_use(source):
    assert violations(source)


@pytest.mark.parametrize("source", [
    "from airflow.providers.google.cloud.hooks.gcs import GCSHook\nGCSHook().get_credentials()",
    "from google.auth.transport.requests import AuthorizedSession",
    "from google.cloud import aiplatform",
])
def test_guard_allows_credentials_and_other_services(source):
    assert violations(source) == []
