"""Names in BigQuery: one bronze dataset, <source>__<endpoint> tables."""
import re
from pathlib import Path

import pytest

from f1data.external_tables import BRONZE_DATASET, LAKE_TABLES, bigquery_external_table_ddl, bronze_table_name

SOURCES_YML = Path(__file__).parents[1] / "dbt" / "models" / "staging" / "_sources.yml"
# Tables DAGs write straight to BigQuery, not over lake files.
NATIVE = {"track__segments", "track__centerline"}


def test_ddl_names_the_table_after_its_source_and_reads_its_folder():
    sql = bigquery_external_table_ddl("track/crossings", ["year", "session_key"], project="p", bucket="b")
    assert "`p.bronze.track__crossings`" in sql
    assert "gs://b/track/crossings/*" in sql


def test_unknown_source_has_no_table():
    with pytest.raises(ValueError, match="unknown source"):
        bronze_table_name("nope", "laps")


def test_dbt_sources_name_tables_that_exist():
    text = SOURCES_YML.read_text(encoding="utf-8")
    known = {bronze_table_name(*t.split("/")) for t in LAKE_TABLES} | NATIVE
    identifiers = re.findall(r"^        identifier: (\S+)$", text, re.M)
    assert len(identifiers) == len(re.findall(r"^      - name: ", text, re.M))
    assert set(identifiers) <= known
    assert set(re.findall(r"^    schema: (\S+)$", text, re.M)) == {BRONZE_DATASET}
