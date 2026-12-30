"""Set up a fresh OpenMetadata through its API, as admin: no clicking through the UI.

    .venv\\Scripts\\python openmetadata\\bootstrap.py --first-login   # once: replace the default password
    .venv\\Scripts\\python openmetadata\\bootstrap.py                 # any time after; safe to rerun

It asks for the admin password (never stored), then makes sure the ingestion-bot may run SPARQL
queries (SPARQL_POLICY in SPARQL_ROLE, for the MCP sparql_query tool) and writes the bot's token
into .env as OM_BOT_JWT, generating one only if the bot has none or its own is about to expire.
"""
import argparse
import base64
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from push_lineage import DEFAULT_HOST, OpenMetadataApi

ADMIN_EMAIL = "admin@open-metadata.org"
DEFAULT_PASSWORD = "admin"  # OpenMetadata's, for the first login only
BOT = "ingestion-bot"
SPARQL_POLICY = "SparqlQueryPolicy"
SPARQL_ROLE = "SparqlQueryRole"
ENV_FILE = Path(__file__).resolve().parent / ".env"
TOKEN_VAR = "OM_BOT_JWT"


def _get(api: OpenMetadataApi, path: str) -> dict | None:
    try:
        return api._call("GET", path)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def login(host: str, password: str, urlopen=None) -> OpenMetadataApi:
    """An API client holding the admin's session token."""
    anonymous = OpenMetadataApi(host, "", **({"urlopen": urlopen} if urlopen else {}))
    reply = anonymous._call("POST", "/v1/users/login", {
        "email": ADMIN_EMAIL, "password": base64.b64encode(password.encode()).decode(),
    })
    return OpenMetadataApi(host, reply["accessToken"], **({"urlopen": urlopen} if urlopen else {}))


def change_password(api: OpenMetadataApi, old: str, new: str) -> None:
    api._call("PUT", "/v1/users/changePassword", {
        "username": ADMIN_EMAIL.split("@")[0], "requestType": "SELF",
        "oldPassword": old, "newPassword": new, "confirmPassword": new,
    })


def ensure_sparql_role(api: OpenMetadataApi) -> list[str]:
    """Create the policy and role if missing and give the role to the bot. Returns what changed."""
    changed = []
    if _get(api, f"/v1/policies/name/{SPARQL_POLICY}") is None:
        api._call("POST", "/v1/policies", {
            "name": SPARQL_POLICY, "displayName": "SPARQL queries",
            "description": "Read-only SPARQL queries, for agents through the MCP sparql_query tool.",
            "rules": [{"name": "ExecuteSparqlQuery", "effect": "allow", "resources": ["rdf"],
                       "operations": ["ExecuteSparqlQuery"]}],
        })
        changed.append(f"created policy {SPARQL_POLICY}")
    role = _get(api, f"/v1/roles/name/{SPARQL_ROLE}")
    if role is None:
        role = api._call("POST", "/v1/roles", {
            "name": SPARQL_ROLE, "displayName": "SPARQL queries",
            "description": "Read-only SPARQL queries.", "policies": [SPARQL_POLICY],
        })
        changed.append(f"created role {SPARQL_ROLE}")
    bot = api._call("GET", f"/v1/users/name/{BOT}?fields=roles")
    if role["id"] not in {r["id"] for r in bot.get("roles", [])}:
        api._call("PATCH", f"/v1/users/{bot['id']}",
                  [{"op": "add", "path": "/roles/-", "value": {"id": role["id"], "type": "role"}}])
        changed.append(f"gave {BOT} the role {SPARQL_ROLE}")
    return changed


def expires_soon(token: str, now: float, margin: float = 86400) -> bool:
    """Whether a JWT's `exp` claim falls within `margin` seconds of `now`; no claim, never."""
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return "exp" in claims and claims["exp"] - now < margin


def bot_token(api: OpenMetadataApi, now: float | None = None) -> tuple[str, bool]:
    """The bot's JWT, generating one without expiry if it has none or its own expires within a
    day. (token, generated)"""
    bot = api._call("GET", f"/v1/users/name/{BOT}")
    token = (_get(api, f"/v1/users/token/{bot['id']}") or {}).get("JWTToken")
    if token and not expires_soon(token, time.time() if now is None else now):
        return token, False
    api._call("PUT", f"/v1/users/generateToken/{bot['id']}", {"id": bot["id"], "JWTTokenExpiry": "Unlimited"})
    return api._call("GET", f"/v1/users/token/{bot['id']}")["JWTToken"], True


def set_env_var(text: str, name: str, value: str) -> str:
    """`text` (a .env file) with `name` set to `value`: its line replaced, or one appended."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == name and not line.lstrip().startswith("#"):
            lines[i] = f"{name}={value}"
            break
    else:
        lines.append(f"{name}={value}")
    return "\n".join(lines) + "\n"


def _new_password() -> str:
    while True:
        new = getpass.getpass("New admin password: ")
        if new and new == getpass.getpass("Again: ") and new != DEFAULT_PASSWORD:
            return new
        print("Empty, the default, or they differ; try again.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--first-login", action="store_true", help="replace the default admin password first")
    args = parser.parse_args(argv)
    host = os.environ.get("OM_HOST_PORT", DEFAULT_HOST)

    if args.first_login:
        new = _new_password()
        change_password(login(host, DEFAULT_PASSWORD), DEFAULT_PASSWORD, new)
        print("admin password changed")
        api = login(host, new)
    else:
        api = login(host, getpass.getpass("Admin password: "))

    for change in ensure_sparql_role(api) or ["SPARQL role already in place"]:
        print(change)
    token, generated = bot_token(api)
    text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
    ENV_FILE.write_text(set_env_var(text, TOKEN_VAR, token), encoding="utf-8")
    print(f"{TOKEN_VAR} written to .env" + (" (new token generated)" if generated else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
