"""DAGs reach GCS and BigQuery only through the include helpers that check it against the declarations.

A DAG, helper or f1data function that opened its own storage or BigQuery client would move data
that no declaration mentions, and nothing else would notice. Static: reads the source, imports nothing.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
AIRFLOW_DIR = ROOT / "airflow"
# The helpers that wrap the clients and report every input and output (include/lineage.py).
REPORTING = {AIRFLOW_DIR / "include" / name
             for name in ("gcloud_lake.py", "gcloud_bronze.py", "gcloud_external_tables.py", "lineage.py")}
# Matched as a prefix of the imported name: "google.cloud.bigquery" covers bigquery_storage too.
FORBIDDEN_PREFIXES = (
    "google.cloud.storage",
    "google.cloud.bigquery",
    "gcsfs",
    "pandas_gbq",
    "pyarrow.fs.GcsFileSystem",
    "airflow.providers.google.cloud.hooks.bigquery",
    "airflow.providers.google.cloud.operators",
    "airflow.providers.google.cloud.transfers",
    "airflow.providers.google.cloud.sensors",
)
FORBIDDEN_EXACT = {"google.cloud"}  # `from google import cloud`, a way round the prefixes
GCS_HOOK_MODULE = "airflow.providers.google.cloud.hooks.gcs"
# GCSHook only for credentials (decisions.py signs its Vertex AI calls with them), never objects.
GCS_HOOK_ALLOWED = {"get_credentials"}
# Those credentials work for any Google API: no direct REST calls to these.
FORBIDDEN_HOSTS = ("storage.googleapis.com", "bigquery.googleapis.com")


def _forbidden(name: str) -> bool:
    return name in FORBIDDEN_EXACT or any(name == p or name.startswith((p + ".", p + "_")) for p in FORBIDDEN_PREFIXES)


def violations(source: str) -> list[str]:
    """Each direct client use in a module's source, as 'line N: what'."""
    tree = ast.parse(source)
    found = []
    hook_names, module_names = set(), set()  # what GCSHook and its module are called here
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if _forbidden(a.name):
                    found.append(f"line {node.lineno}: import {a.name}")
                if a.name == GCS_HOOK_MODULE:
                    module_names.add(a.asname or a.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            full = [f"{node.module}.{a.name}" for a in node.names]
            # The module alone counts unless it's an exact-only name: `from google.cloud import aiplatform` is fine.
            module_alone = node.module not in FORBIDDEN_EXACT and _forbidden(node.module)
            if module_alone or any(_forbidden(n) for n in full):
                found.append(f"line {node.lineno}: from {node.module} import {', '.join(a.name for a in node.names)}")
            for a in node.names:
                if node.module == GCS_HOOK_MODULE and a.name == "GCSHook":
                    hook_names.add(a.asname or a.name)
                if f"{node.module}.{a.name}" == GCS_HOOK_MODULE:
                    module_names.add(a.asname or a.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found += [f"line {node.lineno}: {host}" for host in FORBIDDEN_HOSTS if host in node.value]

    def is_hook(expr) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in hook_names
        return (isinstance(expr, ast.Attribute) and expr.attr == "GCSHook"
                and ast.unparse(expr.value) in module_names)

    allowed = {id(node.value.func) for node in ast.walk(tree)
               if isinstance(node, ast.Attribute) and node.attr in GCS_HOOK_ALLOWED
               and isinstance(node.value, ast.Call) and is_hook(node.value.func)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and is_hook(node) and id(node) not in allowed:
            found.append(f"line {node.lineno}: GCSHook other than GCSHook(...).get_credentials()")
    return found


def _modules():
    for folder in (AIRFLOW_DIR / "dags", AIRFLOW_DIR / "include", ROOT / "src" / "f1data"):
        yield from (p for p in sorted(folder.rglob("*.py")) if p not in REPORTING)


@pytest.mark.parametrize("path", list(_modules()), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_gcs_and_bigquery_go_through_the_reporting_helpers(path):
    assert violations(path.read_text(encoding="utf-8")) == [], (
        "use include.gcloud_lake / gcloud_bronze / gcloud_external_tables, which report lineage")


HOOK = "from airflow.providers.google.cloud.hooks.gcs import GCSHook\n"


@pytest.mark.parametrize("source", [
    "from google.cloud import storage",
    "from google.cloud import bigquery",
    "from google import cloud",
    "import google.cloud.storage",
    "from google.cloud.bigquery import Client",
    "from google.cloud import bigquery_storage",
    "from google.cloud.bigquery_storage import BigQueryReadClient",
    "import gcsfs",
    "import pandas_gbq",
    "from pyarrow.fs import GcsFileSystem",
    "from airflow.providers.google.cloud.hooks.bigquery import BigQueryHook",
    "from airflow.providers.google.cloud.transfers.gcs_to_bigquery import GCSToBigQueryOperator",
    "from airflow.providers.google.cloud.operators.bigquery import BigQueryInsertJobOperator",
    "from airflow.providers.google.cloud.sensors.gcs import GCSObjectExistenceSensor",
    HOOK + "GCSHook().get_conn()",
    HOOK + "GCSHook(gcp_conn_id='x').upload('b', 'o', 'f')",
    HOOK + "hook = GCSHook()\nhook.upload('b', 'o', 'f')",
    "from airflow.providers.google.cloud.hooks.gcs import GCSHook as H\nH().download('b', 'o')",
    "from airflow.providers.google.cloud.hooks import gcs\ngcs.GCSHook().upload('b', 'o', 'f')",
    "import airflow.providers.google.cloud.hooks.gcs as g\ng.GCSHook().get_conn()",
    "session.post('https://storage.googleapis.com/upload/storage/v1/b/x/o')",
    "url = f'https://bigquery.googleapis.com/bigquery/v2/projects/{p}/jobs'",
])
def test_guard_catches_direct_use(source):
    assert violations(source)


@pytest.mark.parametrize("source", [
    HOOK + "GCSHook().get_credentials()",
    "from airflow.providers.google.cloud.hooks.gcs import GCSHook as H\nAuthorizedSession(H().get_credentials())",
    "from google.auth.transport.requests import AuthorizedSession",
    "from google.cloud import aiplatform",
    "import pyarrow.fs\nfrom pyarrow.fs import LocalFileSystem",
    "url = 'https://us-central1-aiplatform.googleapis.com/v1/projects'",
])
def test_guard_allows_credentials_and_other_services(source):
    assert violations(source) == []
