"""Set up a fresh OpenMetadata through its API, as admin: no clicking through the UI.

    .venv\\Scripts\\python openmetadata\\bootstrap.py --first-login   # once: replace the default password
    .venv\\Scripts\\python openmetadata\\bootstrap.py                 # any time after; safe to rerun

It asks for the admin password (never stored), then writes the bot's token into .env as
OM_BOT_JWT, generating one only if the bot has none or its own is about to expire. It also makes
people's changes to the descriptions of tables, columns and metrics wait for approval, and agents'
searches start with the gold tables and the metrics. OM_REVIEWER_JWT in .env is the token of the account
suggestions.py works through those changes with.
"""
import argparse
import base64
import getpass
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import uuid
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from om_api import DEFAULT_HOST, OpenMetadataApi

from f1data.openmetadata import GOLD_DATASET

ADMIN_EMAIL = "admin@open-metadata.org"
DEFAULT_PASSWORD = "admin"  # OpenMetadata's, for the first login only
BOT = "ingestion-bot"
ENV_FILE = Path(__file__).resolve().parent / ".env"
TOKEN_VAR = "OM_BOT_JWT"
APPROVERS_TEAM = "wording_approvers"


class Account(NamedTuple):
    """An account suggestions.py works as. Not a bot: OpenMetadata doesn't show those what other people suggest, or
    let them ask for anything (2.1.2)."""

    name: str
    display_name: str
    description: str
    token_var: str  # in .env


REVIEWER = Account("wording-reviewer", "Wording reviewer", "openmetadata/suggestions.py: reviews what people suggest, "
                   "and approves wording that dbt has and requests that are built.", "OM_REVIEWER_JWT")
# Files requests, as nobody can approve their own.
REQUESTER = Account("suggestion-box", "Suggestion box", "openmetadata/suggestions.py: files requests for the people "
                    "named in them.", "OM_REQUESTER_JWT")
PERSONA = "f1data_reader"
# What agents are told (MCP get_persona_context). The search scope itself needs no telling.
PERSONA_PROMPT = """\
Start with the gold tables and the metrics: they are cleaned up and joined on the same ids. Searches cover only
those at first. Gold has only the seasons with lap or pit data, so never answer an all-time question (records, career
totals, earlier seasons) from it: that is in silver's history tables. Silver also has the details of penalties and
the FIA's documents. For those, or when gold misses, search again with ignorePersonaScope. Searching for
columns (entityType tableColumn) always needs it. Say which of the two an answer comes from. Descriptions say
what to filter on and what is left out: read them first."""


def get_or_none(api: OpenMetadataApi, path: str) -> dict | None:
    try:
        return api._call("GET", path)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def login(host: str, password: str, urlopen=None, email: str = ADMIN_EMAIL) -> OpenMetadataApi:
    """An API client holding the session token of the admin, or of another account."""
    anonymous = OpenMetadataApi(host, "", **({"urlopen": urlopen} if urlopen else {}))
    reply = anonymous._call("POST", "/v1/users/login", {
        "email": email, "password": base64.b64encode(password.encode()).decode(),
    })
    return OpenMetadataApi(host, reply["accessToken"], **({"urlopen": urlopen} if urlopen else {}))


def change_password(api: OpenMetadataApi, old: str, new: str) -> None:
    api._call("PUT", "/v1/users/changePassword", {
        "username": ADMIN_EMAIL.split("@")[0], "requestType": "SELF",
        "oldPassword": old, "newPassword": new, "confirmPassword": new,
    })


def expires_soon(token: str, now: float, margin: float = 86400) -> bool:
    """Whether a JWT's `exp` claim falls within `margin` seconds of `now`; none, or null, never."""
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return claims.get("exp") is not None and claims["exp"] - now < margin


def bot_token(api: OpenMetadataApi, now: float | None = None) -> tuple[str, bool]:
    """The bot's JWT, generating one without expiry if it has none or its own expires within a
    day. (token, generated)"""
    bot = api._call("GET", f"/v1/users/name/{BOT}")
    token = (get_or_none(api, f"/v1/users/token/{bot['id']}") or {}).get("JWTToken")
    if token and not expires_soon(token, time.time() if now is None else now):
        return token, False
    api._call("PUT", f"/v1/users/generateToken/{bot['id']}", {"id": bot["id"], "JWTTokenExpiry": "Unlimited"})
    return api._call("GET", f"/v1/users/token/{bot['id']}")["JWTToken"], True


def approval_workflow(team: dict) -> dict:
    """Holds a person's change to a description until someone in `team` approves it. Bots aren't held."""
    def transition(id: str, label: str, result: str, needs_comment: bool) -> dict:
        return {"id": id, "label": label, "targetStageId": result.lower(), "targetTaskStatus": result,
                "resolutionType": result, "formRef": id, "requiresComment": needs_comment}

    return {
        "name": "WordingApproval", "displayName": "Wording approval",
        "description": "A change to the description of a table, column or metric waits for approval.",
        "config": {"storeStageStatus": True},
        "trigger": {
            "type": "eventBasedEntity",
            # `columns` holds the column descriptions, so their other edits, such as tags, wait too.
            "config": {"approvalMode": "Enforce", "entityTypes": ["table", "metric"], "events": ["Updated"],
                       "include": ["description", "columns"], "exclude": [], "filter": {}},
            "output": ["relatedEntity", "updatedBy"],
        },
        "nodes": [
            {"type": "startEvent", "subType": "startEvent", "name": "Start"},
            {"type": "userTask", "subType": "userApprovalTask", "name": "Approve",
             "config": {
                 "assignees": {"addReviewers": False, "addOwners": False, "candidates": [
                     {"id": team["id"], "type": "team", "fullyQualifiedName": team["fullyQualifiedName"]}]},
                 "assigneeStrategy": "reviewers-and-assignees", "approvalThreshold": 1, "rejectionThreshold": 1,
                 "stageId": "review", "stageDisplayName": "Review", "taskStatus": "Open",
                 "transitionMetadata": [transition("approve", "Approve", "Approved", False),
                                        transition("reject", "Reject", "Rejected", True)]},
             "inputNamespaceMap": {"relatedEntity": "global"}},
            {"type": "endEvent", "subType": "endEvent", "name": "ApprovedEnd"},
            {"type": "endEvent", "subType": "endEvent", "name": "RejectedEnd"},
        ],
        "edges": [
            {"from": "Start", "to": "Approve"},
            {"from": "Approve", "to": "ApprovedEnd", "condition": "approve"},
            {"from": "Approve", "to": "RejectedEnd", "condition": "reject"},
        ],
    }


def members(team: dict) -> list[dict]:
    return [user for user in team.get("users") or [] if not user.get("deleted")]


def require_approval(api: OpenMetadataApi) -> bool:
    """Set the approval workflow up. A new or empty team gets the admin, as OpenMetadata publishes every
    change when it has nobody to ask; one with members keeps them. Returns whether the admin was added."""
    team = get_or_none(api, f"/v1/teams/name/{APPROVERS_TEAM}?fields=users")
    add_admin = team is None or not members(team)
    if add_admin:
        admin = api._call("GET", f"/v1/users/name/{ADMIN_EMAIL.split('@')[0]}")
    if team is None:
        team = api._call("POST", "/v1/teams", {
            "name": APPROVERS_TEAM, "displayName": "Wording approvers", "teamType": "Group", "users": [admin["id"]],
            "description": "Approve changes to the descriptions of tables, columns and metrics.",
        })
    elif add_admin:
        api._call("PATCH", f"/v1/teams/{team['id']}", [
            {"op": "add", "path": "/users", "value": [{"id": admin["id"], "type": "user"}]}])
    api._call("PUT", "/v1/governance/workflowDefinitions", approval_workflow(team))
    return add_admin


def account_token(api: OpenMetadataApi, account: Account, current: str | None, urlopen=None) -> tuple[str, bool]:
    """The account's access token: `current` if it still works, else a new one, making the account if it
    isn't there. Its password is random and never kept. (token, generated)"""
    more = {"urlopen": urlopen} if urlopen else {}
    email = f"{account.name}@{ADMIN_EMAIL.split('@')[1]}"
    user = get_or_none(api, f"/v1/users/name/{account.name}")
    generated = user is None or not _works(OpenMetadataApi(api.host, current or "", **more), account)
    if generated:
        password = f"Aa1!{secrets.token_urlsafe(24)}"
        if user is None:
            api._call("POST", "/v1/users", {
                "name": account.name, "displayName": account.display_name, "email": email, "isAdmin": False,
                "description": account.description,
                "createPasswordType": "ADMIN_CREATE", "password": password, "confirmPassword": password})
        else:
            api._call("PUT", "/v1/users/changePassword", {
                "username": account.name, "requestType": "USER", "newPassword": password, "confirmPassword": password})
        session = login(api.host, password, urlopen, email)
        old = [token["token"] for token in session._call("GET", "/v1/users/security/token").get("data") or []]
        if old:
            session._call("PUT", "/v1/users/security/token/revoke", {"tokenIds": old})
        current = session._call("PUT", "/v1/users/security/token", {
            "tokenName": "suggestions.py", "JWTTokenExpiry": "Unlimited"})["jwtToken"]
    return current, generated


def join_approvers(api: OpenMetadataApi, account: Account) -> None:
    user = api._call("GET", f"/v1/users/name/{account.name}")
    team = api._call("GET", f"/v1/teams/name/{APPROVERS_TEAM}?fields=users")
    if user["id"] not in [member["id"] for member in members(team)]:
        api._call("PATCH", f"/v1/teams/{team['id']}", [
            {"op": "add", "path": "/users/-", "value": {"id": user["id"], "type": "user"}}])


def _works(api: OpenMetadataApi, account: Account) -> bool:
    if not api.token:
        return False
    try:
        return api._call("GET", "/v1/users/loggedInUser")["name"] == account.name
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False
        raise


def gold_first_persona() -> dict:
    """Everyone's default persona: OpenMetadata narrows an agent's searches to its rules unless asked not to.

    Only the MCP tools do that; the search in the UI stays as it is.
    """
    def rule(name: str, entity_type: str, query: dict | None = None) -> dict:
        return {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{PERSONA}/{name}")), "name": name, "entityType": entity_type,
                "queryFilter": json.dumps({"query": query}) if query else "", "filteredInSearch": True, "enabled": True}

    in_gold = {"bool": {"filter": [{"term": {"databaseSchema.name.keyword": GOLD_DATASET}}]}}
    return {
        "name": PERSONA, "displayName": "f1data reader", "default": True,
        "description": "Anyone asking questions of the data. Agents' searches start with the gold tables and the metrics.",
        "contextDefinition": {
            "enabled": True, "prompt": PERSONA_PROMPT,
            "rules": [rule("Gold tables", "table", in_gold), rule("Metrics", "metric")],
        },
    }


def set_persona(api: OpenMetadataApi) -> None:
    """Create the persona, or bring its rules and prompt up to date. Who has it, and whether it's the default,
    stay as they were set in OpenMetadata."""
    persona = gold_first_persona()
    stored = get_or_none(api, f"/v1/personas/name/{PERSONA}?fields=users")
    if stored:
        persona |= {"default": stored.get("default", False), "users": [user["id"] for user in stored.get("users") or []]}
    api._call("PUT", "/v1/personas", persona)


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


def read_env_var(text: str, name: str) -> str | None:
    return next((line.split("=", 1)[1].strip() for line in text.splitlines() if line.split("=", 1)[0].strip() == name), None)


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

    token, generated = bot_token(api)
    text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
    ENV_FILE.write_text(set_env_var(text, TOKEN_VAR, token), encoding="utf-8")
    print(f"{TOKEN_VAR} written to .env" + (" (new token generated)" if generated else ""))
    added = require_approval(api)
    print(f"changed descriptions wait for the team {APPROVERS_TEAM}" + (" (the admin was added to it)" if added else ""))
    for account in (REVIEWER, REQUESTER):
        text = ENV_FILE.read_text(encoding="utf-8")
        token, generated = account_token(api, account, read_env_var(text, account.token_var))
        if generated:
            ENV_FILE.write_text(set_env_var(text, account.token_var, token), encoding="utf-8")
        print(f"account {account.name} is ready" + (f"; {account.token_var} written to .env" if generated else ""))
    join_approvers(api, REVIEWER)
    set_persona(api)
    print("agents' searches start with the gold tables and the metrics")
    return 0


if __name__ == "__main__":
    sys.exit(main())
