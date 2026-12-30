import csv
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from f1data.formula1.race_reports import Article
from f1data.formula1.retirements import (
    CATEGORIES,
    CERTAINTIES,
    RESPONSE_SCHEMA,
    SCHEMA,
    VERSION,
    lake_name_of,
    request_body,
    to_rows,
    to_table,
)
from f1data.gemini import ExtractionError

REPORT = "formula1/race_reports/year=2024/china.html"
ARTICLE = Article("https://www.formula1.com/en/latest/article/a.1Z", "A wins", datetime(2024, 4, 21, 9, tzinfo=UTC),
                  ("B stopped on Lap 20 – an “apparent” engine issue.", "C retired."))
CODES = Path(__file__).parents[2] / "dbt" / "seeds" / "history" / "retirement_codes.csv"


def _response(retirements) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": json.dumps({"retirements": retirements})}]},
                            "finishReason": "STOP"}],
            "modelVersion": "m", "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3, "thoughtsTokenCount": 2}}


def test_rows_fit_the_schema_and_check_the_quote():
    rows = to_rows(REPORT, ARTICLE, _response([
        {"driver": "B", "category": "power_unit", "certainty": "suspected", "cause": "engine", "lap": 20,
         "quote": 'B stopped on lap 20 - an "apparent" engine issue'},
        {"driver": "C", "category": "not_stated", "certainty": "stated", "quote": "C retired with a broken gearbox."},
    ]))
    assert [(r["driver"], r["certainty"], r["quote_in_report"]) for r in rows] == [
        ("B", "suspected", True), ("C", None, False)]
    table = to_table(rows)
    assert table.schema == SCHEMA and table.num_rows == 2
    assert table["race"].to_pylist() == ["china", "china"]
    assert table["output_tokens"].to_pylist() == [5, 5] and table["version"].to_pylist() == [VERSION] * 2


def test_a_driver_listed_twice_keeps_the_firmest_cause():
    def entry(driver, category, certainty, cause):
        return {"driver": driver, "category": category, "certainty": certainty, "cause": cause, "quote": "C retired."}

    rows = to_rows(REPORT, ARTICLE, _response([
        entry("B", "collision", "inferred", "early contact"), entry("B", "gearbox", "stated", "gearbox"),
        entry("C", "brakes", "suspected", "brakes"), entry("C", "not_stated", None, None),
        entry("D", "collision", "stated", "first"), entry("D", "crash", "stated", "second"),
    ]))
    assert [(r["driver"], r["cause"]) for r in rows] == [("B", "gearbox"), ("C", "brakes"), ("D", "second")]


def test_a_race_everyone_finished_is_an_empty_table():
    assert to_table(to_rows(REPORT, ARTICLE, _response([]))).num_rows == 0


def test_an_answer_without_retirements_is_an_error():
    with pytest.raises(ExtractionError):
        to_rows(REPORT, ARTICLE, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{}"}]}}]})


def test_the_whole_report_is_sent():
    text = request_body(ARTICLE)["contents"][0]["parts"][0]["text"]
    assert ARTICLE.title in text and ARTICLE.text in text


def test_lake_name():
    assert lake_name_of(REPORT) == "formula1/retirements/year=2024/china.parquet"


def test_every_row_column_the_model_fills_is_in_the_schema():
    asked = RESPONSE_SCHEMA["properties"]["retirements"]["items"]["properties"]
    assert set(asked) <= set(SCHEMA.names)


def test_dbt_codes_match():
    with CODES.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for field, codes in (("category", CATEGORIES), ("certainty", CERTAINTIES)):
        assert {r["code"]: r["description"] for r in rows if r["field"] == field} == codes
