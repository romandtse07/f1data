"""Every dbt test has a data quality dimension, and classify_tests.py copies them. Offline."""

import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
DBT = ROOT / "dbt"
DIMENSIONS = {"accuracy", "completeness", "consistency", "integrity", "uniqueness", "validity"}


@pytest.fixture(scope="module")
def script():
    sys.path.insert(0, str(ROOT / "openmetadata"))
    try:
        import classify_tests
    finally:
        sys.path.remove(str(ROOT / "openmetadata"))
    return classify_tests


def _declared(node):
    """(type, own dimension) of every test under a data_tests key, however deep."""
    if isinstance(node, list):
        for item in node:
            yield from _declared(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in ("data_tests", "tests") and isinstance(value, list):
                for test in value:
                    if isinstance(test, str):
                        yield test, None
                    else:
                        kind, args = next(iter(test.items()))
                        yield kind, (((args or {}).get("config") or {}).get("meta") or {}).get("dimension")
            else:
                yield from _declared(value)


def test_every_test_in_yaml_has_a_dimension(script):
    defaults = script.type_defaults()
    found = {t for folder in ("models", "seeds") for ext in ("*.yml", "*.yaml")
             for f in (DBT / folder).rglob(ext) for t in _declared(yaml.safe_load(f.read_text(encoding="utf-8")))}
    assert ("not_null", None) in found
    assert {own or defaults.get(kind) for kind, own in found} | set(defaults.values()) <= DIMENSIONS


@pytest.mark.parametrize("path", sorted((DBT / "tests").glob("*.sql")), ids=lambda p: p.stem)
def test_every_sql_test_has_a_dimension(path):
    found = re.search(r"meta=\{'dimension': '(\w+)'\}", path.read_text(encoding="utf-8"))
    assert found and found[1] in DIMENSIONS


def test_a_tests_own_dimension_beats_its_types(script):
    def node(name, kind=None, **meta):
        return {"resource_type": "test", "name": name, "config": {"meta": meta},
                "test_metadata": {"name": kind} if kind else None}

    manifest = {"nodes": {
        "a": node("a", "not_null"), "b": node("b", "not_null", dimension="accuracy"),
        "c": node("c", dimension="consistency"), "d": node("d"), "m": {"resource_type": "model", "name": "m"}}}
    assert script.dimensions(manifest, {"not_null": "completeness"}) == {
        "a": "completeness", "b": "accuracy", "c": "consistency", "d": None}


class Api:
    def __init__(self):
        self.patched = []

    def _call(self, method, path, body=None):
        if method == "PATCH":
            self.patched.append((path.rsplit("/", 1)[1], body[0]["op"], body[0]["value"]["id"]))
            return {}
        if "/dimensions" in path:
            return {"data": [{"name": "Accuracy", "id": "acc"}, {"name": "Validity", "id": "val"}]}
        if "&after=" not in path:
            return {"data": [{"id": "1", "name": "new"}, {"id": "2", "name": "same", "dataQualityDimension": {"id": "acc"}}],
                    "paging": {"after": "x=="}}
        assert path.endswith("&after=x%3D%3D")
        return {"data": [{"id": "3", "name": "moved", "dataQualityDimension": {"id": "acc"}},
                         {"id": "4", "name": "not dbt's"}], "paging": {}}


def test_classify_patches_only_what_differs(script):
    wanted = {"new": "accuracy", "same": "accuracy", "moved": "validity", "none": None}
    api = Api()
    assert script.classify(api, wanted, dry_run=True) == 2 and not api.patched
    assert script.classify(api, wanted) == 2
    assert api.patched == [("1", "add", "acc"), ("3", "replace", "val")]


def test_classify_refuses_a_dimension_the_catalog_lacks(script):
    with pytest.raises(ValueError, match="acuracy"):
        script.classify(Api(), {"new": "acuracy"})
