"""The OpenMetadata REST calls the scripts here make, over urllib (no SDK, so they run with the main .venv)."""

import html
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from f1data.openmetadata import CONTAINER, TABLE, EntityRef  # noqa: E402

# Not localhost: Windows tries IPv6 first, where the server does not listen, and every call waits 2 s.
DEFAULT_HOST = "http://127.0.0.1:8585/api"
_ENTITY_PATHS = {TABLE: "tables", CONTAINER: "containers"}


def description_of(entity: dict) -> str:
    """An entity's or column's description as it was written: one with a "<" is stored with its symbols
    encoded ("&lt;", "&#39;"; 2.1.2)."""
    return html.unescape(entity.get("description") or "").strip()


class OpenMetadataApi:
    """A client holding a bearer token (none before logging in). `urlopen` is swappable for tests."""

    def __init__(self, host: str, token: str, urlopen=urllib.request.urlopen):
        self.host = host.rstrip("/")
        self.token = token
        self.urlopen = urlopen

    def _call(self, method: str, path: str, body: dict | list | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {
            "Content-Type": "application/json-patch+json" if method == "PATCH" else "application/json",
            "Accept": "application/json",
        }
        if self.token:  # none before logging in
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(f"{self.host}{path}", data=data, method=method, headers=headers)
        with self.urlopen(request) as response:
            raw = response.read()
        if path.endswith("/changePassword"):  # answers with a sentence
            return {}
        return json.loads(raw) if raw else {}

    def entity_id(self, ref: EntityRef) -> str | None:
        """The entity's id, or None if OpenMetadata doesn't have it."""
        path = f"/v1/{_ENTITY_PATHS[ref.type]}/name/{urllib.parse.quote(ref.fqn, safe='')}"
        try:
            return self._call("GET", path)["id"]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def put(self, path: str, body: dict) -> dict:
        """Create or update (OpenMetadata's PUT on a collection)."""
        return self._call("PUT", path, body)
