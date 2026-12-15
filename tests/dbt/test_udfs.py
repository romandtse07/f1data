import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("sync_udfs", Path(__file__).parents[2] / "dbt" / "sync_udfs.py")
sync_udfs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sync_udfs)


@pytest.mark.parametrize("name", sorted(sync_udfs.UDFS))
def test_udf_body_is_its_module(name):
    assert sync_udfs.udf_path(name).read_text(encoding="utf-8") == sync_udfs.udf_body(name), (
        f"dbt/functions/{name}.py is out of date: run dbt/sync_udfs.py"
    )


@pytest.mark.parametrize("name", sorted(sync_udfs.UDFS))
def test_udf_body_survives_bigquery_quoting(name):
    # dbt wraps the body in r'''...''' and renders it as Jinja.
    body = sync_udfs.udf_body(name)
    assert "'''" not in body
    assert not any(tok in body for tok in ("{{", "{%", "{#"))
