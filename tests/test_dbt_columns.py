"""The columns dbt's yml files describe exist in the models and seeds, read from their SQL and headers.

dbt itself doesn't fail on a description of a column that isn't there. Nothing here asks BigQuery.
"""
import csv
import re
from functools import cache
from pathlib import Path

import pytest

DBT = Path(__file__).parents[1] / "dbt"
MODELS = {p.stem: p for p in (DBT / "models").rglob("*.sql")}
SEEDS = {p.stem: p for p in (DBT / "seeds").rglob("*.csv")}


# A model's columns, from its SQL

_REF = re.compile(r"\{\{\s*ref\(\s*'(\w+)'\s*\)\s*\}\}")
_SOURCE = re.compile(r"\{\{\s*source\(\s*'(\w+)'\s*,\s*'(\w+)'\s*\)\s*\}\}")
# In one pattern, so an apostrophe in a comment starts no string and a -- in a string no comment.
_COMMENT_OR_STRING = re.compile(r"--[^\n]*|\br?'(?:[^'\\]|\\.)*'|'(?:[^'\\]|\\.)*'")


def _plain(sql: str) -> str:
    """The SQL with comments, strings and Jinja gone; ref('x') left as ref_x, source() as source_a__b."""
    sql = re.sub(r"\{#.*?#\}", " ", sql, flags=re.DOTALL)
    sql = _SOURCE.sub(r"source_\1__\2", _REF.sub(r"ref_\1", sql))
    sql = re.sub(r"\{%.*?%\}", " ", re.sub(r"\{\{.*?\}\}", "0", sql, flags=re.DOTALL), flags=re.DOTALL)
    return _COMMENT_OR_STRING.sub(lambda m: " " if m.group().startswith("--") else "''", sql)


def _top_level(sql: str) -> str:
    """The SQL with everything inside brackets blanked, positions kept."""
    out, depth = [], 0
    for c in sql:
        if c in ")]":
            depth -= 1
        out.append(c if depth == 0 else " ")
        if c in "([":
            depth += 1
    return "".join(out)


def _selected(sql: str, ctes: dict[str, str]) -> set[str]:
    """The names a query's first select gives; `select *` is followed into the one thing it reads."""
    top = _top_level(sql)
    start = re.search(r"\bselect\b(\s+distinct\b)?", top)
    end = re.compile(r"\bfrom\b").search(top, start.end())
    items, last = [], start.end()
    for comma in [m.start() for m in re.finditer(",", top[: end.start()]) if m.start() >= start.end()]:
        items.append((last, comma))
        last = comma + 1
    items.append((last, end.start()))
    names = set()
    for a, b in items:
        shown = top[a:b].strip()
        if shown.startswith("*"):
            read = re.match(r"\s*(\w+)", top[end.end():]).group(1)
            names |= _selected(ctes[read], ctes) if read in ctes else columns(read.removeprefix("ref_"))
            dropped = re.search(r"except\s*\(([^)]*)\)", sql[a:b])
            names -= set(re.findall(r"\w+", dropped.group(1))) if dropped else set()
        else:
            name = re.search(r"(\w+)$", shown)
            assert name, f"can't name the column {sql[a:b].strip()!r}: give it an alias"
            names.add(name.group(1))
    return names


@cache
def columns(name: str) -> frozenset[str]:
    """A model's or seed's column names."""
    if name in SEEDS:
        with SEEDS[name].open(encoding="utf-8", newline="") as f:
            return frozenset(next(csv.reader(f)))
    sql = _plain(MODELS[name].read_text(encoding="utf-8"))
    top = _top_level(sql)
    ctes, body = {}, 0
    if re.match(r"\s*with\b", top):
        for m in re.finditer(r"\b(\w+)\s+as\s+\(", top):
            close = top.index(")", m.end())
            ctes[m.group(1)] = sql[m.end():close]
            body = close + 1
            if not re.match(r"\s*,", top[body:]):
                break
    return frozenset(_selected(sql[body:], ctes))


def test_every_models_columns_can_be_read():
    for name in [*MODELS, *SEEDS]:
        assert columns(name), name


def test_the_columns_dbt_describes_are_among_those_read():
    yaml = pytest.importorskip("yaml")
    described = 0
    # Not all of dbt/: a build leaves folders named like these files in dbt/target.
    for path in [p for folder in ("models", "seeds") for p in (DBT / folder).rglob("_*.yml")]:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for node in [*doc.get("models", []), *doc.get("seeds", [])]:
            for column in node.get("columns", []):
                assert column["name"] in columns(node["name"]), f"{node['name']}.{column['name']}"
                described += 1
    assert described


def test_a_missing_column_is_noticed():
    assert "lap_number" in columns("stg_openf1__laps")
    assert "lap_no" not in columns("stg_openf1__laps")
