"""Every table is in mappings.ttl, and what it says of a table fits the schemas and the dbt models.

Bronze columns and their types come from the parquet schemas in f1data, silver ones from the
models' SQL (names only) and the seeds' headers. Nothing here asks BigQuery.
"""
import csv
import re
from functools import cache
from pathlib import Path

import pyarrow as pa
import pytest
from rdflib import OWL, RDF, RDFS, XSD, Graph, URIRef

from f1data import fia, jolpica, multiviewer, track
from f1data.external_tables import BRONZE_DATASET, LAKE_TABLES, bronze_table_name
from f1data.fia import articles, decisions, document_index, documents, regulations
from f1data.jolpica import history
from f1data.lake import lake_table, split_lake_table
from f1data.multiviewer.track_layout import LAYOUT_SCHEMA
from f1data.ontology import ASSET, CORE, MAP, MAPPINGS, load
from f1data.openf1 import SOURCE as OPENF1
from f1data.openf1.extract import DIM_KEYS, FCT_COLUMNS, dim_table
from f1data.track.alignment import ALIGNMENT_ENDPOINT, ALIGNMENT_SCHEMA
from f1data.track.crossings import CROSSINGS_ENDPOINT, CROSSINGS_SCHEMA
from f1data.track.drawn_layout import DRAWN_LAYOUT_ENDPOINT
from f1data.track.outline import OUTLINE_ENDPOINT, OUTLINE_SCHEMA
from f1data.track.segments import (
    CENTERLINE_ENDPOINT,
    CENTERLINE_SCHEMA,
    SEGMENTS_ENDPOINT,
    SEGMENTS_SCHEMA,
)

ROOT = Path(__file__).parents[2]
DBT = ROOT / "dbt"
SILVER_DATASET = "silver"
# Bronze tables Airflow loads itself, over no lake file.
NATIVE_TABLES = {(track.SOURCE, SEGMENTS_ENDPOINT): SEGMENTS_SCHEMA, (track.SOURCE, CENTERLINE_ENDPOINT): CENTERLINE_SCHEMA}
# Lake folders with no table that rows are read from.
FILE_FOLDERS = {lake_table(fia.SOURCE, folder) for folder in (documents.FOLDER, regulations.FOLDER)}


def _bronze_schemas() -> dict[str, pa.Schema]:
    """Every bronze table's columns: its files', and the year= folder every lake file is under (lake_name)."""
    schemas = {
        **{(OPENF1, e): dim_table(e, []).schema for e in DIM_KEYS},
        **{(OPENF1, e): pa.schema([*columns.items(), ("extras", pa.string())]) for e, columns in FCT_COLUMNS.items()},
        **{(jolpica.SOURCE, e): history.schema(e) for e in history.ENDPOINTS},
        (multiviewer.SOURCE, "track_layout"): LAYOUT_SCHEMA,
        (track.SOURCE, DRAWN_LAYOUT_ENDPOINT): LAYOUT_SCHEMA,
        (track.SOURCE, OUTLINE_ENDPOINT): OUTLINE_SCHEMA,
        (track.SOURCE, ALIGNMENT_ENDPOINT): ALIGNMENT_SCHEMA,
        (track.SOURCE, CROSSINGS_ENDPOINT): CROSSINGS_SCHEMA,
        (fia.SOURCE, fia.PROVISIONS_ENDPOINT): articles.SCHEMA,
        (fia.SOURCE, fia.DOCUMENT_INDEX_ENDPOINT): document_index.SCHEMA,
        (fia.SOURCE, fia.DECISIONS_ENDPOINT): decisions.SCHEMA,
        **NATIVE_TABLES,
    }
    return {
        f"{BRONZE_DATASET}.{bronze_table_name(*key)}":
            schema if key in NATIVE_TABLES or "year" in schema.names else schema.append(pa.field("year", pa.int64()))
        for key, schema in schemas.items()
    }


BRONZE = _bronze_schemas()


def _silver_name(path: Path, root: Path) -> str:
    """The table a model or seed builds, as dbt/macros/generate_alias_name.sql names it."""
    domain = path.relative_to(root).parts[0]
    return f"{SILVER_DATASET}.{path.stem if domain == 'staging' else f'{domain}__{path.stem}'}"


MODELS = {p.stem: p for p in (DBT / "models").rglob("*.sql")}
SEEDS = {p.stem: p for p in (DBT / "seeds").rglob("*.csv")}
SILVER = {**{name: _silver_name(p, DBT / "models") for name, p in MODELS.items()},
          **{name: _silver_name(p, DBT / "seeds") for name, p in SEEDS.items()}}
MODEL_OF = {table: name for name, table in SILVER.items()}
TABLES = {*BRONZE, *SILVER.values()}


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
            names |= _selected(ctes[read], ctes) if read in ctes else columns(SILVER[read.removeprefix("ref_")])
            dropped = re.search(r"except\s*\(([^)]*)\)", sql[a:b])
            names -= set(re.findall(r"\w+", dropped.group(1))) if dropped else set()
        else:
            name = re.search(r"(\w+)$", shown)
            assert name, f"can't name the column {sql[a:b].strip()!r}: give it an alias"
            names.add(name.group(1))
    return names


@cache
def columns(table: str) -> frozenset[str]:
    """A silver table's column names."""
    name = MODEL_OF[table]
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


@cache
def _reads(table: str) -> frozenset[str]:
    """The tables a model reads itself; none for a seed or a bronze table."""
    if MODEL_OF.get(table) not in MODELS:
        return frozenset()
    sql = MODELS[MODEL_OF[table]].read_text(encoding="utf-8")
    return frozenset({SILVER[ref] for ref in _REF.findall(sql)}
                     | {f"{BRONZE_DATASET}.{bronze_table_name(*source)}" for source in _SOURCE.findall(sql)})


@cache
def _inputs(table: str) -> frozenset[str]:
    """Every table a model reads, straight or through other models."""
    return _reads(table).union(*map(_inputs, _reads(table)))


@pytest.fixture(scope="module")
def mappings() -> Graph:
    return load(MAPPINGS)


def _name(asset: URIRef) -> str:
    return str(asset).removeprefix(str(ASSET))


def _mapped(mappings: Graph) -> dict[str, URIRef]:
    """Every table with an entry of its own, by name."""
    status = {a for a in mappings.subjects(MAP.status) if a.startswith(ASSET)}
    described = {a for prop in (MAP.rowIs, MAP.noClass) for a in mappings.subjects(prop) if a.startswith(ASSET)}
    return {_name(a): a for a in status | described if (a, MAP.columnOf, None) not in mappings}


def _bronze_type(table: str, path: list[str]) -> pa.DataType | None:
    """The type of a column, or of a field in a repeated column's elements; None if there is none."""
    fields = BRONZE[table]
    for i, part in enumerate(path):
        names = fields.names if isinstance(fields, pa.Schema) else [f.name for f in fields] if pa.types.is_struct(fields) else []
        if part not in names:
            return None
        fields = fields.field(part).type
        if i < len(path) - 1 and pa.types.is_list(fields):
            fields = fields.value_type
    return fields


def test_the_schemas_here_cover_every_bronze_table():
    external = {f"{BRONZE_DATASET}.{bronze_table_name(*split_lake_table(t))}" for t in LAKE_TABLES}
    native = {f"{BRONZE_DATASET}.{bronze_table_name(*key)}" for key in NATIVE_TABLES}
    assert set(BRONZE) == external | native
    # NATIVE_TABLES is every table a DAG loads.
    loads = [m for p in (ROOT / "airflow" / "dags").rglob("*.py")
             for m in re.findall(r"replace_bronze_table\(\s*(\w+)\.SOURCE,\s*(\w+)", p.read_text(encoding="utf-8"))]
    assert {source for source, _ in loads} == {"track"}
    assert {endpoint for _, endpoint in loads} == {"SEGMENTS_ENDPOINT", "CENTERLINE_ENDPOINT"}


def test_every_table_has_a_class_or_a_reason_for_none(mappings):
    mapped = _mapped(mappings)
    assert not TABLES - set(mapped), "tables missing from mappings.ttl"
    assert not set(mapped) - TABLES, "tables in mappings.ttl that don't exist"
    for name, asset in mapped.items():
        said = [*mappings.objects(asset, MAP.rowIs), *mappings.objects(asset, MAP.noClass)]
        assert len(said) == 1, f"{name}: needs one map:rowIs or map:noClass"
        assert str(mappings.value(asset, MAP.status)) in ("draft", "reviewed"), f"{name}: status"


def test_mapped_columns_exist(mappings):
    for column, parent in mappings.subject_objects(MAP.columnOf):
        dataset, table, *path = _name(column).split(".")
        table = f"{dataset}.{table}"
        assert path and _name(parent) == ".".join([table, *path[:-1]]), f"{column} isn't named after {parent}"
        assert table in TABLES, f"{column}: no such table"
        if table in BRONZE:
            assert _bronze_type(table, path) is not None, f"{column}: no such column"
        else:
            assert len(path) == 1 and path[0] in columns(table), f"{column}: no such column"


def test_a_column_mapped_on_a_table_is_mapped_where_a_model_passes_it_on(mappings):
    mapped = {_name(c) for c in mappings.subjects(MAP.columnOf)}
    missing = {f"{table}.{column} (mapped on {source})"
               for table in SILVER.values() for source in _reads(table) for column in columns(table)
               if f"{source}.{column}" in mapped and f"{table}.{column}" not in mapped}
    assert not missing, "map these, or say with map:noClass why they mean something else"


def test_a_mapped_column_says_something(mappings):
    for column in mappings.subjects(MAP.columnOf):
        assert any((column, p, None) in mappings
                   for p in (MAP.rowIs, MAP.identifies, MAP.holds, MAP.codesFrom, MAP.noClass)), column


def test_everything_is_described_in_one_place():
    subjects = re.findall(r"^(asset:\S+|<[^>]+>) ", MAPPINGS.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(subjects) > len(TABLES)
    assert {s for s in subjects if subjects.count(s) > 1} == set()


def _fits(range_: URIRef, type_: pa.DataType) -> bool:
    return type_ is not None and {
        XSD.integer: pa.types.is_integer,
        XSD.double: pa.types.is_floating,
        XSD.string: pa.types.is_string,
        XSD.boolean: pa.types.is_boolean,
        XSD.dateTime: pa.types.is_timestamp,
    }[range_](type_)


def test_bronze_columns_have_their_propertys_type(mappings):
    core = load(CORE)
    checked = 0
    for column, prop in mappings.subject_objects(MAP.holds):
        dataset, *path = _name(column).split(".")
        if dataset != BRONZE_DATASET:
            continue  # silver, or a vocabulary
        type_ = _bronze_type(f"{dataset}.{path[0]}", path[1:])
        for range_ in core.objects(prop, RDFS.range):
            assert _fits(range_, type_), f"{column}: {type_} doesn't fit {prop}'s {range_}"
            checked += 1
    assert checked


def test_built_from_names_real_inputs(mappings):
    for asset, source in mappings.subject_objects(MAP.builtFrom):
        table, name = _name(asset), _name(source)
        assert name in TABLES | FILE_FOLDERS, f"{table}: no such source {name}"
        assert name != table, table
        if table in MODEL_OF:
            assert name in _inputs(table), f"{table} no longer reads {name}"


def test_models_and_computed_tables_say_what_they_are_built_from(mappings):
    # Where the row has a class. Seeds are kept by hand, and other bronze tables come from the source they're named after.
    computed = {t for t in BRONZE if t.startswith(f"{BRONZE_DATASET}.{track.SOURCE}__")}
    for name in computed | {SILVER[m] for m in MODELS}:
        asset = ASSET[name]
        if (asset, MAP.rowIs, None) in mappings:
            assert (asset, MAP.builtFrom, None) in mappings, f"{name}: needs map:builtFrom"


def test_code_columns_and_vocabularies_match_up(mappings):
    vocabularies = set(mappings.subjects(RDF.type, MAP.Vocabulary))
    used = set()
    for column, vocabulary in mappings.subject_objects(MAP.codesFrom):
        assert (column, MAP.columnOf, None) in mappings, column
        assert vocabulary in vocabularies, f"{column}: {vocabulary} is no vocabulary"
        used.add(vocabulary)
    assert used == vocabularies, "a vocabulary no column takes its codes from"


def test_scoped_by_and_missing_keys_are_core_properties(mappings):
    core = load(CORE)
    for prop in (MAP.scopedBy, MAP.keyNotInTable):
        for column, target in mappings.subject_objects(prop):
            assert any((target, RDF.type, t) in core for t in (OWL.ObjectProperty, OWL.DatatypeProperty)), f"{column} -> {target}"


# The SQL reader itself

def test_every_models_columns_can_be_read():
    for name, table in SILVER.items():
        assert columns(table), name


def test_the_columns_dbt_describes_are_among_those_read():
    yaml = pytest.importorskip("yaml")
    described = 0
    # Not all of dbt/: a build leaves folders named like these files in dbt/target.
    for path in [p for folder in ("models", "seeds") for p in (DBT / folder).rglob("_*.yml")]:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for node in [*doc.get("models", []), *doc.get("seeds", [])]:
            for column in node.get("columns", []):
                assert column["name"] in columns(SILVER[node["name"]]), f"{node['name']}.{column['name']}"
                described += 1
    assert described


def test_a_missing_column_is_noticed():
    assert "lap_number" in columns(f"{SILVER_DATASET}.stg_openf1__laps")
    assert "lap_no" not in columns(f"{SILVER_DATASET}.stg_openf1__laps")
    assert _bronze_type(f"{BRONZE_DATASET}.openf1__laps", ["lap_number"]) is None  # it's in payload
    assert pa.types.is_integer(_bronze_type(f"{BRONZE_DATASET}.fia__document_index", ["year"]))  # the folder's
    assert _bronze_type(f"{BRONZE_DATASET}.track__segments", ["year"]) is None  # no folders: loaded, not external
    assert pa.types.is_string(_bronze_type(f"{BRONZE_DATASET}.fia__decisions", ["penalties", "unit"]))
