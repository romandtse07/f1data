"""Ask Gemini on Vertex AI for a JSON answer in a fixed schema.

Nothing here knows who it acts as: the caller passes a session that adds credentials
(google.auth.transport.requests.AuthorizedSession, a requests.Session). Prompts, schemas and
what an answer means belong to the modules that ask.
"""
import json

import requests

from f1data.web import REQUEST_TIMEOUT_S

MODEL = "gemini-3.8-flash"
LOCATION = "global"


class ExtractionError(Exception):
    """Gemini answered, but not with a usable answer (blocked, cut off, not the schema).

    Not a requests.HTTPError, so f1data.web.is_transient says no and nothing retries it.
    """


def url(project: str, model: str = MODEL) -> str:
    return (f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/{LOCATION}"
            f"/publishers/google/models/{model}:generateContent")


def request_body(parts: list[dict], schema: dict, *, thinking: str) -> dict:
    """A generateContent request for one JSON answer in `schema`, as repeatable as Gemini gets."""
    return {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "thinkingConfig": {"thinkingLevel": thinking},
        },
    }


def generate(session: requests.Session, body: dict, *, project: str, model: str = MODEL) -> dict:
    """The generateContent response; requests.HTTPError on an error status (f1data.web.is_transient sorts them)."""
    r = session.post(url(project, model), json=body, timeout=REQUEST_TIMEOUT_S)
    r.raise_for_status()
    return r.json()


def answer(response: dict, required: str) -> dict:
    """The JSON object Gemini returned; ExtractionError if there is none or it lacks the `required` key."""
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
    if not isinstance(found, dict) or required not in found:
        raise ExtractionError(f"answer has no {required!r}: {text[:200]!r}")
    return found


def usage(response: dict) -> dict:
    """The row columns that say what answered and what it cost; output_tokens includes thinking."""
    used = response.get("usageMetadata", {})
    return {
        "model": response.get("modelVersion"),
        "input_tokens": used.get("promptTokenCount"),
        "output_tokens": (used.get("candidatesTokenCount") or 0) + (used.get("thoughtsTokenCount") or 0),
    }
