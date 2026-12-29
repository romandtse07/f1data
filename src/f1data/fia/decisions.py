"""What each stewards' decision decided, read from its PDF by Gemini on Vertex AI.

The title only says what a decision is about (f1data.fia.document_index); the outcome, the
penalties, who was involved and the articles cited are in the PDF. Gemini reads the PDF and
answers in RESPONSE_SCHEMA, whose closed vocabularies are the tuples below. One row per decision,
one file per PDF, written once:

    fia/decisions/year=<season>/<the PDF's name>.parquet

Tested 2026-12-23 on gemini-3.8-flash with thinking low: decisions from 2022-2026 (penalties,
no further action, a protest, a right of review, a reprimand on a team principal) all read right.

Nothing here knows who it acts as: the caller passes a session that adds credentials
(google.auth.transport.requests.AuthorizedSession, a requests.Session).

    response = extract(session, pdf_bytes, project="my-project")
    row = to_row("fia/documents/year=2025/event=.../....pdf", response)
"""
import base64
import json
import re

import pyarrow as pa
import requests

from f1data.fia import DECISIONS_ENDPOINT, SOURCE
from f1data.fia.document_index import SESSIONS
from f1data.lake import lake_name
from f1data.web import REQUEST_TIMEOUT_S

ENDPOINT = DECISIONS_ENDPOINT
# The document_index kinds that are stewards' decisions: an infringement is one that found a breach
# (and carries the penalty), a decision any other (mostly no further action, protests, reviews).
KINDS = ("infringement", "decision")
MODEL = "gemini-3.8-flash"
LOCATION = "global"
# Thinking adds tokens without helping on these short, fixed-form documents.
THINKING = "low"
# Bump when the prompt, the schema or the clean-up changes, so files from before can be told apart
# (and read again with the DAG's `outdated`).
VERSION = 1

OUTCOMES = {
    "penalty": "A penalty was imposed (including a reprimand or a suspended one).",
    "no_further_action": "The stewards took no further action.",
    "dismissed": "A protest or petition was not admissible, so its merits were never decided.",
    "rejected": "A protest or petition was admissible, heard and refused on its merits.",
    "upheld": "A protest was admissible and upheld.",
    "granted": "A right of review was granted (significant new element found).",
    "other": "Anything else: an earlier decision amended, a hearing's outcome without a penalty.",
}
ROLES = {
    "subject": "The car, team or person the decision is about; a protest's target is the subject.",
    "other_party": "Also involved (the other car in a collision), but not the subject.",
    "protester": "Lodged a protest.",
    "petitioner": "Asked for a right of review.",
}
PENALTY_TYPES = ("time", "drive_through", "stop_go", "grid", "pit_lane_start", "back_of_grid", "fine", "reprimand",
                 "warning", "penalty_points", "disqualification", "lap_time_deleted", "other")
UNITS = ("seconds", "places", "points", "EUR", "USD", "laps")
PENALISED = ("driver", "team", "person")
REGULATIONS = {
    "f1_regulations": "The single FIA Formula 1 Regulations from 2026, sectioned A-F (provisions like B1.8.6).",
    "sporting": "The FIA Formula 1 Sporting Regulations, before 2026.",
    "technical": "The FIA Formula 1 Technical Regulations, before 2026.",
    "financial": "The FIA Formula 1 Financial Regulations, before 2026.",
    "power_unit_financial": "The FIA Formula 1 Power Unit Financial Regulations, before 2026.",
    "isc": "The FIA International Sporting Code.",
    "isc_appendix_l": "Appendix L of the International Sporting Code (driving conduct, licences).",
    "isc_appendix_other": "Any other appendix of the International Sporting Code.",
    "other": "Anything else (event notes, race director's instructions, FIA statutes).",
}
CITATION_ROLES = {
    "basis": "The decision rests on it: the breach, the penalty or the procedure the stewards applied.",
    "boilerplate": "Standard wording every decision carries, such as the right of appeal.",
}

PROMPT = ("This is an FIA Formula 1 stewards' decision. Extract what it decides. Use only what the document says; "
          "null where it says nothing. Penalty points go in their own penalty entry.")


def _described(values: dict[str, str]) -> str:
    return " ".join(f"{k}: {v}" for k, v in values.items())


def _str(**kw) -> dict:
    return {"type": "STRING", **kw}


def _null(type_: str, **kw) -> dict:
    return {"type": type_, "nullable": True, **kw}


RESPONSE_SCHEMA = {"type": "OBJECT", "properties": {
    "document_number": _null("INTEGER"),
    "session": _str(nullable=True, enum=list(SESSIONS),
                    description="The session of the incident. Sprint Shootout counts as Sprint Qualifying. Null if none."),
    "incident_time": _str(nullable=True, description="HH:MM, 24-hour: the time of the incident itself, from the 'Time' "
                          "row next to the driver. Never the document's own issue time in the header. Null if the "
                          "decision has no incident time."),
    "lap": _null("INTEGER"),
    "parties": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "car_number": _null("INTEGER"),
        "competitor": _str(nullable=True, description="Team name as printed."),
        "person": _str(nullable=True, description="Only for a named person who is not the car's driver "
                       "(team principal, team member)."),
        "role": _str(enum=list(ROLES), description=_described(ROLES))},
        "required": ["role"]}},
    "outcome": _str(enum=list(OUTCOMES), description=_described(OUTCOMES)),
    "penalties": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "type": _str(enum=list(PENALTY_TYPES)),
        "amount": _null("NUMBER"),
        "unit": _str(nullable=True, enum=list(UNITS)),
        "suspended": {"type": "BOOLEAN"},
        "on": _str(enum=list(PENALISED)),
        "car_number": _null("INTEGER"),
        "as_stated": _str()},
        "required": ["type", "suspended", "on", "as_stated"]}},
    "citations": {"type": "ARRAY", "description": "Every article the document cites, one entry per provision.",
                  "items": {"type": "OBJECT", "properties": {
        "regulation": _str(enum=list(REGULATIONS), description=_described(REGULATIONS)),
        "chapter": _str(nullable=True, description="Chapter or appendix inside the regulation, e.g. 'IV' for "
                        "Appendix L Chapter IV."),
        "provision": _str(description="The number only, no 'Article' and no lettered paragraph: '28.3', '12.2.1', "
                          "'B1.8.6', '2'."),
        "paragraph": _str(nullable=True, description="Lettered or roman sub-paragraph without brackets: 'd', 'k', 'iii'."),
        "role": _str(enum=list(CITATION_ROLES), description=_described(CITATION_ROLES)),
        "as_stated": _str()},
        "required": ["regulation", "provision", "role", "as_stated"]}},
    "offence": _str(description="One short line, as the document states it."),
    "reason_summary": _str()},
    "required": ["parties", "outcome", "penalties", "citations", "offence", "reason_summary"]}

_PARTY = pa.struct([
    ("car_number", pa.int32()), ("competitor", pa.string()), ("person", pa.string()), ("role", pa.string()),
])
_PENALTY = pa.struct([
    ("type", pa.string()), ("amount", pa.float64()), ("unit", pa.string()), ("suspended", pa.bool_()),
    ("on", pa.string()), ("car_number", pa.int32()), ("as_stated", pa.string()),
])
_CITATION = pa.struct([
    ("regulation", pa.string()), ("chapter", pa.string()), ("provision", pa.string()), ("paragraph", pa.string()),
    ("role", pa.string()), ("as_stated", pa.string()),
])
SCHEMA = pa.schema([
    ("document", pa.string()),            # the lake object, as in document_index
    ("document_number", pa.int32()),      # as printed in the PDF
    ("session", pa.string()),             # SESSIONS
    ("incident_time", pa.string()),       # HH:MM, local, as printed
    ("lap", pa.int32()),
    ("outcome", pa.string()),             # OUTCOMES
    ("offence", pa.string()),
    ("reason_summary", pa.string()),
    ("parties", pa.list_(_PARTY)),        # role: ROLES
    ("penalties", pa.list_(_PENALTY)),    # type: PENALTY_TYPES, unit: UNITS, on: PENALISED
    ("citations", pa.list_(_CITATION)),   # regulation: REGULATIONS, role: CITATION_ROLES
    ("model", pa.string()),               # the model version that answered
    ("version", pa.int16()),              # VERSION
    ("input_tokens", pa.int32()),
    ("output_tokens", pa.int32()),        # thinking included
])

_DOCUMENT = re.compile(r"^fia/documents/year=(\d{4})/(?:[^/]+/)*([^/]+)\.pdf$", re.IGNORECASE)
_TIME = re.compile(r"^(\d{1,2})[:.](\d\d)")
# "12.2.1.c", "54.4 (c)", "2 d)", "B1.8.6 a": a lettered or roman paragraph after the number.
_PARAGRAPH = re.compile(r"^(.*?\d)[\s.]*\(?([a-z]|[ivx]+)\)?$")
_ARTICLE = re.compile(r"^(?:art(?:icle)?s?\.?\s+)", re.IGNORECASE)


class ExtractionError(Exception):
    """Gemini answered, but not with a usable decision (blocked, cut off, not the schema).

    Not a requests.HTTPError, so f1data.web.is_transient says no and nothing retries it.
    """


def url(project: str, model: str = MODEL) -> str:
    return (f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/{LOCATION}"
            f"/publishers/google/models/{model}:generateContent")


def request_body(pdf: bytes) -> dict:
    return {
        "contents": [{"role": "user", "parts": [
            {"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(pdf).decode()}},
            {"text": PROMPT},
        ]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
            "thinkingConfig": {"thinkingLevel": THINKING},
        },
    }


def extract(session: requests.Session, pdf: bytes, *, project: str, model: str = MODEL) -> dict:
    """Gemini's generateContent response for one decision PDF.

    requests.HTTPError on an error status (a 429 or 5xx is transient: f1data.web.is_transient).
    ExtractionError when the answer isn't a decision (see decision()).
    """
    r = session.post(url(project, model), json=request_body(pdf), timeout=REQUEST_TIMEOUT_S)
    r.raise_for_status()
    response = r.json()
    decision(response)
    return response


def decision(response: dict) -> dict:
    """The decision Gemini returned, as RESPONSE_SCHEMA's object; ExtractionError if there is none."""
    candidates = response.get("candidates") or []
    if not candidates:
        raise ExtractionError(f"no answer: {response.get('promptFeedback')}")
    finish = candidates[0].get("finishReason")
    if finish != "STOP":
        raise ExtractionError(f"answer not finished: {finish}")
    text = "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", []) if not p.get("thought"))
    try:
        found = json.loads(text)
    except json.JSONDecodeError as e:
        raise ExtractionError(f"answer is not JSON: {text[:200]!r}") from e
    if not isinstance(found, dict) or "outcome" not in found:
        raise ExtractionError(f"answer is not a decision: {text[:200]!r}")
    return found


def to_row(document: str, response: dict) -> dict:
    """One SCHEMA row for the decision PDF `document` (its lake object) from extract()'s response."""
    d = decision(response)
    usage = response.get("usageMetadata", {})
    return {
        "document": document,
        "document_number": d.get("document_number"),
        "session": d.get("session"),
        "incident_time": _time(d.get("incident_time")),
        "lap": d.get("lap"),
        "outcome": d["outcome"],
        "offence": d.get("offence"),
        "reason_summary": d.get("reason_summary"),
        "parties": [{k: p.get(k) for k in _PARTY.names} for p in d.get("parties") or []],
        "penalties": [{k: p.get(k) for k in _PENALTY.names} for p in d.get("penalties") or []],
        "citations": [_citation(c) for c in d.get("citations") or []],
        "model": response.get("modelVersion"),
        "version": VERSION,
        "input_tokens": usage.get("promptTokenCount"),
        "output_tokens": (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
    }


def _time(value: str | None) -> str | None:
    """HH:MM, or None for anything that isn't a time of day."""
    m = _TIME.match(value or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _citation(c: dict) -> dict:
    """The citation with its provision bare: "Article 12.2.1.c" is provision 12.2.1, paragraph c."""
    row = {k: c.get(k) for k in _CITATION.names}
    provision = _ARTICLE.sub("", (row["provision"] or "").strip())
    m = _PARAGRAPH.match(provision)
    if m:
        provision = m.group(1)
        row["paragraph"] = row["paragraph"] or m.group(2)
    row["provision"] = provision
    if row["paragraph"]:
        row["paragraph"] = row["paragraph"].strip("() .").lower() or None
    return row


def to_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SCHEMA)


def lake_name_of(document: str) -> str:
    """fia/decisions/year=<season>/<PDF's name>.parquet for a season document PDF in the lake."""
    m = _DOCUMENT.match(document)
    if not m:
        raise ValueError(f"not a season document PDF in the lake (fia/documents/year=YYYY/.../<name>.pdf): {document!r}")
    return lake_name(SOURCE, ENDPOINT, int(m.group(1)), file_name=f"{m.group(2)}.parquet")
