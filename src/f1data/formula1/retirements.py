"""Who retired from each race and why, read from its Formula1.com report by Gemini on Vertex AI.

One row per driver the report says didn't finish, one file per report, written once:

    formula1/retirements/year=2024/china.parquet

A report is written on race day, so a cause is the first one given ("a suspected hydraulic
leak"): certainty says how firmly. `quote` is the sentence it rests on, checked against the
report (quote_in_report), since a model can make one up. A driver the report doesn't mention has
no row; one it mentions without a cause has category not_stated.

    response = extract(session, article, project="my-project")
    rows = to_rows("formula1/race_reports/year=2024/china.html", article, response)
"""
import re

import pyarrow as pa
import requests

from f1data import gemini
from f1data.formula1 import RETIREMENTS_ENDPOINT, SOURCE
from f1data.formula1.race_reports import Article, split_report_name
from f1data.gemini import MODEL
from f1data.lake import lake_name

ENDPOINT = RETIREMENTS_ENDPOINT
THINKING = "low"
# Bump when the prompt, the schema or the clean-up changes, so files from before can be told apart
# (and read again with the DAG's `outdated`).
VERSION = 1

# dbt/seeds/history/retirement_codes.csv repeats these two for BigQuery; a test keeps it in step.
CATEGORIES = {
    "collision": "Contact with another car, or damage or a puncture from it, however long the car carried on.",
    "crash": "Spun, crashed or got stuck with no other car involved and no car failure given as the reason.",
    "power_unit": "Engine or power unit, including a loss of power.",
    "gearbox": "Gearbox, clutch or transmission.",
    "hydraulics": "Hydraulics.",
    "brakes": "Brakes.",
    "cooling": "Overheating, or a water or cooling system fault.",
    "electrical": "Electrics or electronics.",
    "suspension": "Suspension or steering, not broken by contact.",
    "wheel": "A wheel loose or badly fitted.",
    "puncture": "A puncture or tyre failure not caused by contact.",
    "technical": "A technical or mechanical problem the report doesn't name, or one that fits nothing above.",
    "other": "Anything else: the driver unwell, withdrawn by the team, excluded.",
    "not_stated": "The report says the car retired but not why.",
}
CERTAINTIES = {
    "stated": "The report gives the cause as fact.",
    "suspected": "The report hedges: suspected, apparent, seemingly.",
    "inferred": "The report tells of a problem earlier in the race but doesn't say it ended the race.",
}

PROMPT = ("This is Formula1.com's report on a Formula 1 Grand Prix. List every driver who did not finish the race: "
          "retired, crashed out or stopped on track, including one who stopped near the end and may still be "
          "classified. Leave out drivers who finished, never started, were disqualified, or who dropped out of "
          "another session (practice, qualifying, the Sprint). Use only what the report says, not what you know of "
          "the race. If a car failure led to a spin or a crash, the category is the failure.")


def _described(values: dict[str, str]) -> str:
    return " ".join(f"{k}: {v}" for k, v in values.items())


RESPONSE_SCHEMA = {"type": "OBJECT", "properties": {
    "retirements": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "driver": {"type": "STRING", "description": "Full name, as the report prints it."},
        "category": {"type": "STRING", "enum": list(CATEGORIES), "description": _described(CATEGORIES)},
        "certainty": {"type": "STRING", "nullable": True, "enum": list(CERTAINTIES),
                      "description": _described(CERTAINTIES) + " Null if the category is not_stated."},
        "cause": {"type": "STRING", "nullable": True,
                  "description": "A few words: 'suspected hydraulic leak', 'hit from behind by Stroll'."},
        "lap": {"type": "INTEGER", "nullable": True, "description": "The lap it retired on, if the report says."},
        "quote": {"type": "STRING", "description": "The one sentence of the report that best gives the cause (or the "
                  "retirement, if there is no cause), copied exactly."}},
        "required": ["driver", "category", "quote"]}}},
    "required": ["retirements"]}

SCHEMA = pa.schema([
    ("report", pa.string()),              # the lake object
    ("race", pa.string()),                # the race in Formula1.com's URLs: china
    ("url", pa.string()),
    ("title", pa.string()),
    ("published", pa.timestamp("us", tz="UTC")),
    ("driver", pa.string()),              # as the report prints it
    ("category", pa.string()),            # CATEGORIES
    ("certainty", pa.string()),           # CERTAINTIES; null when not_stated
    ("cause", pa.string()),
    ("lap", pa.int32()),
    ("quote", pa.string()),
    ("quote_in_report", pa.bool_()),      # false: the model reworded it, so read the report
    ("model", pa.string()),               # the model version that answered
    ("version", pa.int16()),              # VERSION
    ("input_tokens", pa.int32()),         # the whole report's, on each of its rows
    ("output_tokens", pa.int32()),        # thinking included
])


def request_body(article: Article) -> dict:
    return gemini.request_body([{"text": f"{PROMPT}\n\n{article.title}\n\n{article.text}"}], RESPONSE_SCHEMA,
                               thinking=THINKING)


def extract(session: requests.Session, article: Article, *, project: str, model: str = MODEL) -> dict:
    """Gemini's response for one report; errors as f1data.gemini's generate and answer."""
    response = gemini.generate(session, request_body(article), project=project, model=model)
    gemini.answer(response, "retirements")
    return response


def to_rows(report: str, article: Article, response: dict) -> list[dict]:
    """SCHEMA rows for the saved report `report` (its lake object) from extract()'s response, one per driver."""
    _, race = split_report_name(report)
    text = _comparable(article.text)
    rows = []
    for r in _one_per_driver(gemini.answer(response, "retirements")["retirements"]):
        quote = _comparable(r["quote"])
        rows.append({
            "report": report,
            "race": race,
            "url": article.url,
            "title": article.title,
            "published": article.published,
            "driver": r["driver"],
            "category": r["category"],
            "certainty": None if r["category"] == "not_stated" else r.get("certainty"),
            "cause": r.get("cause"),
            "lap": r.get("lap"),
            "quote": r["quote"],
            "quote_in_report": bool(quote) and quote in text,
            "version": VERSION,
            **gemini.usage(response),
        })
    return rows


def _one_per_driver(retirements: list[dict]) -> list[dict]:
    """A driver listed twice (an early knock, then the retirement) keeps the firmest cause, the later of equals."""
    def firmness(r: dict) -> int:
        if r["category"] == "not_stated":
            return 0
        certainties = list(CERTAINTIES)  # firmest first
        return len(certainties) - certainties.index(r["certainty"]) if r.get("certainty") in certainties else 1

    kept: dict[str, dict] = {}
    for r in retirements:
        key = _comparable(r["driver"])
        if key not in kept or firmness(r) >= firmness(kept[key]):
            kept[key] = r
    return list(kept.values())


def _comparable(text: str) -> str:
    """Letters and digits only: a copied quote often differs in dashes, quote marks and spaces."""
    return re.sub(r"\W+", " ", text.lower()).strip()


def to_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SCHEMA)


def lake_name_of(report: str) -> str:
    """formula1/retirements/year=<season>/<race>.parquet for a saved report."""
    year, race = split_report_name(report)
    return lake_name(SOURCE, ENDPOINT, year, file_name=f"{race}.parquet")
