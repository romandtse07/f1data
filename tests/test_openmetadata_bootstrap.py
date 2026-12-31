"""openmetadata/bootstrap.py against a faked OpenMetadata."""

import base64
import io
import json
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

OM_DIR = Path(__file__).parents[1] / "openmetadata"
HOST = "http://om:8585/api"


@pytest.fixture(scope="module")
def bootstrap():
    sys.path.insert(0, str(OM_DIR))
    try:
        import bootstrap
    finally:
        sys.path.remove(str(OM_DIR))
    return bootstrap


class FakeServer:
    def __init__(self, existing=(), bot_roles=(), token=None):
        self.existing = set(existing)  # paths that answer GET
        self.bot_roles = list(bot_roles)
        self.token = token
        self.requests = []

    def __call__(self, request):
        method, path = request.get_method(), request.full_url.removeprefix(HOST)
        body = json.loads(request.data) if request.data else None
        self.requests.append((method, path, body, request.headers))
        reply = {}
        if (method, path) == ("POST", "/v1/users/login"):
            reply = {"accessToken": "session"}
        elif method == "GET" and path == "/v1/users/name/ingestion-bot?fields=roles":
            reply = {"id": "bot", "roles": [{"id": r} for r in self.bot_roles]}
        elif method == "GET" and path == "/v1/users/name/ingestion-bot":
            reply = {"id": "bot"}
        elif method == "GET" and path == "/v1/users/token/bot":
            reply = {"JWTToken": self.token}
        elif method == "PUT" and path == "/v1/users/generateToken/bot":
            self.token = "fresh"
        elif method == "POST" and path == "/v1/roles":
            reply = {"id": "role1"}
        elif method == "GET":
            if path not in self.existing:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
            reply = {"id": "role1"}
        return io.BytesIO(json.dumps(reply).encode())

    def writes(self):
        return [(m, p) for m, p, _, _ in self.requests if m != "GET"]


def test_login_sends_the_password_base64_and_uses_the_session(bootstrap):
    fake = FakeServer()
    api = bootstrap.login(HOST, "s3cret", urlopen=fake)
    assert fake.requests[0][2] == {"email": bootstrap.ADMIN_EMAIL, "password": base64.b64encode(b"s3cret").decode()}
    assert "Authorization" not in fake.requests[0][3]
    assert api.token == "session"


def test_bot_token_is_reused_and_generated_only_when_missing(bootstrap):
    old = _jwt({"sub": "bot"})
    api = bootstrap.login(HOST, "pw", urlopen=FakeServer(token=old))
    assert bootstrap.bot_token(api) == (old, False)
    fake = FakeServer(token=None)
    assert bootstrap.bot_token(bootstrap.login(HOST, "pw", urlopen=fake)) == ("fresh", True)
    assert ("PUT", "/v1/users/generateToken/bot") in fake.writes()


def test_env_var_replaces_its_line_or_is_appended(bootstrap):
    text = "# OM_BOT_JWT= is the bot's\nA=1\nOM_BOT_JWT=\nB=2\n"
    assert bootstrap.set_env_var(text, "OM_BOT_JWT", "t") == "# OM_BOT_JWT= is the bot's\nA=1\nOM_BOT_JWT=t\nB=2\n"
    assert bootstrap.set_env_var("A=1", "OM_BOT_JWT", "t") == "A=1\nOM_BOT_JWT=t\n"


def _jwt(claims):
    part = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"h.{part}.s"


def test_expiry_is_read_from_the_token(bootstrap):
    assert bootstrap.expires_soon(_jwt({"exp": 1000}), now=999)
    assert not bootstrap.expires_soon(_jwt({"exp": 10**6}), now=0)
    assert not bootstrap.expires_soon(_jwt({"sub": "bot"}), now=0)
    assert not bootstrap.expires_soon(_jwt({"exp": None}), now=0)  # what "Unlimited" gives


def test_an_expiring_token_is_replaced(bootstrap):
    fake = FakeServer(token=_jwt({"exp": 100}))
    assert bootstrap.bot_token(bootstrap.login(HOST, "pw", urlopen=fake), now=50) == ("fresh", True)


class TeamServer(FakeServer):
    """Answers with the approvers' team, there already or once created."""

    users = ()

    def __call__(self, request):
        method, path = request.get_method(), request.full_url.removeprefix(HOST)
        team = {"id": "team1", "fullyQualifiedName": "wording_approvers", "users": list(self.users)}
        if (method, path) == ("POST", "/v1/teams") or path in self.existing:
            super().__call__(request)
            return io.BytesIO(json.dumps(team).encode())
        if path == "/v1/users/name/admin":
            return io.BytesIO(b'{"id": "admin1"}')
        return super().__call__(request)


def test_descriptions_wait_for_a_team_that_starts_with_the_admin(bootstrap):
    fake = TeamServer()
    assert bootstrap.require_approval(bootstrap.OpenMetadataApi(HOST, "t", urlopen=fake)) is True
    sent = {path: body for method, path, body, _ in fake.requests if method != "GET"}
    assert sent["/v1/teams"]["users"] == ["admin1"]
    workflow = sent["/v1/governance/workflowDefinitions"]
    held = workflow["trigger"]["config"]
    assert held["approvalMode"] == "Enforce" and held["entityTypes"] == ["table", "metric"]
    assert held["include"] == ["description", "columns"]
    assert workflow["nodes"][1]["config"]["assignees"]["candidates"][0]["id"] == "team1"


def test_a_team_with_members_keeps_them_and_an_empty_one_gets_the_admin(bootstrap):
    fake = TeamServer(existing=["/v1/teams/name/wording_approvers?fields=users"])
    api = bootstrap.OpenMetadataApi(HOST, "t", urlopen=fake)
    fake.users = [{"id": "someone"}]
    assert bootstrap.require_approval(api) is False
    assert fake.writes() == [("PUT", "/v1/governance/workflowDefinitions")]
    fake.users = []
    assert bootstrap.require_approval(api) is True
    assert ("PATCH", "/v1/teams/team1") in fake.writes()


def test_agents_search_gold_and_the_metrics_first(bootstrap):
    persona = bootstrap.gold_first_persona()
    assert persona["default"] is True
    context = persona["contextDefinition"]
    assert len(context["prompt"]) <= 8000  # OpenMetadata's limit
    tables, metrics = context["rules"]
    assert json.loads(tables["queryFilter"])["query"]["bool"]["filter"] == [{"term": {"databaseSchema.name.keyword": "gold"}}]
    assert (metrics["entityType"], metrics["queryFilter"]) == ("metric", "")
    assert all(rule["filteredInSearch"] for rule in context["rules"])
    assert context == bootstrap.gold_first_persona()["contextDefinition"]  # the same ids on every run


def test_a_persona_already_there_keeps_its_users_and_default(bootstrap):
    sent = []

    def api(stored):
        def call(method, path, body=None):
            if method == "GET":
                if stored is None:
                    raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
                return stored
            sent.append((method, path, body))
        return SimpleNamespace(_call=call)

    bootstrap.set_persona(api(None))
    assert sent[-1][:2] == ("PUT", "/v1/personas") and sent[-1][2] == bootstrap.gold_first_persona()
    bootstrap.set_persona(api({"default": False, "users": [{"id": "u1", "type": "user"}]}))
    assert sent[-1][2]["default"] is False and sent[-1][2]["users"] == ["u1"]
    assert sent[-1][2]["contextDefinition"] == bootstrap.gold_first_persona()["contextDefinition"]
