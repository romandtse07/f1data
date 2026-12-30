import json
from pathlib import Path

import pytest
import requests

from f1data.fia.decisions import (
    CITATION_ROLES,
    OUTCOMES,
    PENALISED,
    PENALTY_TYPES,
    REGULATIONS,
    RESPONSE_SCHEMA,
    ROLES,
    SCHEMA,
    SESSIONS,
    UNITS,
    VERSION,
    _citation,
    _time,
    decision,
    extract,
    lake_name_of,
    request_body,
    to_row,
    to_table,
)
from f1data.gemini import ExtractionError
from f1data.web import is_transient

FIXTURES = Path(__file__).parent / "fixtures"
SPAIN = "fia/documents/year=2023/event=spanish_grand_prix/2023-06-04T1316_2023_Spanish_Grand_Prix_-_Decision_-_Team_Principal_-_MoneyGram_Haas_F1_Team.pdf"
SINGAPORE = "fia/documents/year=2022/event=singapore_grand_prix/2022-10-02T1713_2022_Singapore_Grand_Prix_-_Decision_-_Car_1_-_Turn_7_incident_with_car_20.pdf"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _response(text: str, finish: str = "STOP") -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}]}


def test_spain_reprimand_on_a_team_principal():
    # Saved Vertex answer (gemini-3.8-flash, 2026-12-23): the model gave "12.2.1.c" and paragraph "c".
    row = to_row(SPAIN, _fixture("decision_spain_2023_team_principal.json"))
    assert row["outcome"] == "penalty"
    assert [(p["role"], p["car_number"], p["person"]) for p in row["parties"]] == [
        ("subject", None, "Guenther Steiner")]
    assert [(p["type"], p["on"]) for p in row["penalties"]] == [("reprimand", "person")]
    assert [(c["regulation"], c["provision"], c["paragraph"]) for c in row["citations"]] == [
        ("isc", "12.2.1", "c"), ("isc", "12.2.1", "f"), ("isc", "12.2.1", "k")]
    assert row["model"] == "gemini-3.8-flash"
    assert row["version"] == VERSION
    assert row["input_tokens"] > 0 and row["output_tokens"] > 0


def test_singapore_appendix_l_citation():
    row = to_row(SINGAPORE, _fixture("decision_singapore_2022_car_1.json"))
    assert (row["session"], row["incident_time"], row["lap"], row["outcome"]) == ("Race", "21:09", 1, "no_further_action")
    assert [(p["role"], p["car_number"]) for p in row["parties"]] == [("subject", 1), ("other_party", 20)]
    assert [(c["regulation"], c["chapter"], c["provision"], c["paragraph"]) for c in row["citations"]] == [
        ("isc_appendix_l", "IV", "2", "d")]


def test_rows_fit_the_schema():
    rows = [to_row(SPAIN, _fixture("decision_spain_2023_team_principal.json")),
            to_row(SINGAPORE, _fixture("decision_singapore_2022_car_1.json"))]
    table = to_table(rows)
    assert table.schema == SCHEMA
    assert table.num_rows == 2


@pytest.mark.parametrize("given, provision, paragraph", [
    ("28.3", "28.3", None),
    ("B1.8.6", "B1.8.6", None),
    ("12.2.1.c", "12.2.1", "c"),
    ("54.4 (c)", "54.4", "c"),
    ("2 d)", "2", "d"),
    ("Article 34.7", "34.7", None),
    ("Art. 12.4.1 iii", "12.4.1", "iii"),
    ("Appendix 4", "Appendix 4", None),
])
def test_citation_provision_is_bare(given, provision, paragraph):
    row = _citation({"regulation": "sporting", "provision": given, "role": "basis", "as_stated": given})
    assert (row["provision"], row["paragraph"]) == (provision, paragraph)


def test_citation_keeps_a_given_paragraph():
    row = _citation({"regulation": "isc", "provision": "12.2.1.k", "paragraph": "(K)", "role": "basis"})
    assert (row["provision"], row["paragraph"]) == ("12.2.1", "k")


@pytest.mark.parametrize("given, expected", [
    ("13:00", "13:00"), ("9:05", "09:05"), ("21.09", "21:09"), ("2023-06-01", None), ("25:00", None), (None, None),
])
def test_time(given, expected):
    assert _time(given) == expected


@pytest.mark.parametrize("response", [
    {"promptFeedback": {"blockReason": "OTHER"}},
    _response('{"outcome": "penalty"', finish="MAX_TOKENS"),
    _response("not json"),
    _response('["a list"]'),
])
def test_unusable_answers_raise(response):
    with pytest.raises(ExtractionError):
        decision(response)


def test_thought_parts_are_skipped():
    response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": "thinking...", "thought": True}, {"text": '{"outcome": "no_further_action"}'}]}}]}
    assert decision(response)["outcome"] == "no_further_action"


class _Session:
    def __init__(self, status: int, body: dict):
        self.status, self.body, self.posted = status, body, None

    def post(self, url, **kw):
        self.posted = (url, kw["json"])
        r = requests.Response()
        r.status_code = self.status
        r._content = json.dumps(self.body).encode()
        return r


def test_extract_posts_the_pdf_and_returns_the_answer():
    session = _Session(200, _fixture("decision_singapore_2022_car_1.json"))
    response = extract(session, b"%PDF-1.4", project="p")
    url, body = session.posted
    assert url.endswith("/projects/p/locations/global/publishers/google/models/gemini-3.8-flash:generateContent")
    assert body == request_body(b"%PDF-1.4")
    assert decision(response)["outcome"] == "no_further_action"


def test_busy_model_is_transient():
    with pytest.raises(requests.HTTPError) as e:
        extract(_Session(503, {"error": {"code": 503}}), b"%PDF", project="p")
    assert is_transient(e.value)


def test_lake_name():
    assert lake_name_of(SPAIN) == (
        "fia/decisions/year=2023/2023-06-04T1316_2023_Spanish_Grand_Prix_-_Decision_-_Team_Principal_-_MoneyGram_Haas_F1_Team.parquet")
    with pytest.raises(ValueError):
        lake_name_of("fia/regulations/year=2023/x.pdf")


def test_vocabularies_match_the_schema():
    props = RESPONSE_SCHEMA["properties"]
    assert props["outcome"]["enum"] == list(OUTCOMES)
    assert props["session"]["enum"] == list(SESSIONS)
    assert props["parties"]["items"]["properties"]["role"]["enum"] == list(ROLES)
    penalty = props["penalties"]["items"]["properties"]
    assert (penalty["type"]["enum"], penalty["unit"]["enum"], penalty["on"]["enum"]) == (
        list(PENALTY_TYPES), list(UNITS), list(PENALISED))
    citation = props["citations"]["items"]["properties"]
    assert (citation["regulation"]["enum"], citation["role"]["enum"]) == (list(REGULATIONS), list(CITATION_ROLES))


def test_kinds_are_stewards_documents():
    from f1data.fia.decisions import KINDS
    from f1data.fia.document_index import KINDS as INDEX_KINDS
    assert set(KINDS) <= set(INDEX_KINDS)
    assert {INDEX_KINDS[k][0] for k in KINDS} == {"stewards"}
