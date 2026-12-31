"""The metrics in dbt's yml files compute from columns their model has, and name real ones in their text.

`dbt parse` checks the rest of a metric, but not the SQL in its expr.
"""
import re

import pytest
import yaml
from test_dbt_columns import DBT, MODELS, columns

SQL_WORDS = {"if", "is", "not", "null", "nullif"}
METRICS = [
    (model["name"], metric)
    for path in sorted((DBT / "models").rglob("*.yml"))
    for model in yaml.safe_load(path.read_text(encoding="utf-8")).get("models") or []
    for metric in model.get("metrics") or []
]


@pytest.mark.parametrize("model, metric", METRICS, ids=lambda x: x if isinstance(x, str) else x["name"])
def test_a_metric_uses_columns_that_exist(model, metric):
    known = {m["name"] for _, m in METRICS} if metric["type"] == "derived" else columns(model)
    assert set(re.findall(r"[a-z_]\w*", metric.get("expr", ""))) - SQL_WORDS <= known
    for table, column in re.findall(r"\b((?:dim|fact)_\w+)\.(\w+)", metric["description"]):
        assert table in MODELS and column in columns(table), f"{table}.{column}"


def test_there_are_metrics():
    assert METRICS
