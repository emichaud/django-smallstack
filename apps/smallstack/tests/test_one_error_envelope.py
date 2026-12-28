"""Every failure answers in one envelope, on every surface (OPS25).

REST answered ``{"errors": {"__all__": [...]}}``, ``{"errors": {"<field>":
[...]}}`` or ``{"error": "<sentence>"}`` depending on the route; MCP refused
with ``{"error": {"code", "message"}}``, ``{"error": "<sentence>"}`` or a
JSON-RPC error with nothing but a number. This walks representative failures
of each kind and asserts the one shape:

- REST (any JSON error, 400 and up): ``{"error": {"code", "message"}}``, the
  old ``errors`` kept alongside;
- an MCP tool's refusal: ``{"error": {"code", "message"}}`` in its result;
- a JSON-RPC error: the same object as ``error.data``.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()

CODES = {
    "invalid_argument",
    "validation_error",
    "not_authenticated",
    "not_permitted",
    "not_found",
    "method_not_allowed",
    "conflict",
    "rate_limited",
    "unsupported",
    "internal_error",
}


def _assert_envelope(error, where: str) -> None:
    assert isinstance(error, dict), f"{where}: error is {error!r}"
    assert error.get("code") in CODES, f"{where}: code {error.get('code')!r}"
    assert isinstance(error.get("message"), str) and error["message"], f"{where}: message {error!r}"


@pytest.fixture
def admin():
    return User.objects.create_superuser("env-admin", "env@example.com", "pw")


@pytest.fixture
def token(admin):
    return APIToken.create_token(user=admin, name="env")[1]


@pytest.fixture
def rest(token):
    return Client(headers={"authorization": f"Bearer {token}"})


@pytest.fixture
def board_pk(rest):
    resp = rest.post(
        "/smallstack/api/dashboards/boards/",
        json.dumps({"name": "Env", "slug": "env-board", "visibility": "personal"}),
        content_type="application/json",
    )
    assert resp.status_code == 201
    return resp.json()["id"]


BOARDS = "/smallstack/api/dashboards/boards/"


def _rest_failures(rest, board_pk):
    anon = Client()
    bad = Client(headers={"authorization": "Bearer nope"})
    yield "no token", anon.get(BOARDS, HTTP_ACCEPT="application/json")
    yield "bad token", bad.get(BOARDS)
    yield "crud 404", rest.get(f"{BOARDS}999999/")
    yield "crud 405", rest.put(BOARDS, "{}", "application/json")
    yield "crud invalid JSON", rest.post(BOARDS, "{nope", "application/json")
    yield "crud field validation", rest.post(BOARDS, json.dumps({"visibility": "personal"}), "application/json")
    yield "crud bad filter", rest.get(BOARDS, {"ordering": "nope"})
    yield "crud misspelt param", rest.get(BOARDS, {"sort": "name"})
    yield "crud 412", rest.patch(f"{BOARDS}{board_pk}/", "{}", "application/json", HTTP_IF_MATCH='"stale"')
    yield "auth token bad creds", anon.post(
        "/api/auth/token/", json.dumps({"username": "x", "password": "y"}), "application/json"
    )
    yield "unknown api route", rest.get("/api/no-such-route/")
    yield "dashboards api 404", rest.get("/smallstack/dashboards/api/boards/no-such/values/")
    yield "dashboards api bad body", rest.post("/smallstack/dashboards/api/preview/", "[]", "application/json")
    yield "dashboards api 405", rest.put("/smallstack/dashboards/api/components/", "{}", "application/json")
    yield "dashboards card bad x", rest.post(
        "/smallstack/dashboards/api/boards/env-board/cells/",
        json.dumps({"type": "metric", "dataset": "smallstack_users", "agg": "count", "x": 1.5}),
        "application/json",
    )
    yield "dataset unknown", rest.get("/smallstack/dashboards/api/datasets/no_such/schema/")
    yield "calendar bad window", rest.get("/smallstack/calendar/api/events/", {"start": "garbage"})
    yield "logger record 404", rest.get("/api/logger/records/999999/")


def test_every_rest_failure_carries_the_envelope(rest, board_pk):
    seen = 0
    for where, resp in _rest_failures(rest, board_pk):
        assert resp.status_code >= 400, f"{where}: {resp.status_code}"
        assert resp["Content-Type"].startswith("application/json"), f"{where}: {resp['Content-Type']}"
        body = resp.json()
        _assert_envelope(body.get("error"), where)
        seen += 1
    assert seen >= 18


def test_old_keys_stay_alongside(rest, board_pk):
    resp = rest.post(BOARDS, json.dumps({"visibility": "personal"}), "application/json")
    body = resp.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["fields"]["name"] == body["errors"]["name"]  # the old field dict, unchanged
    resp = rest.get(f"{BOARDS}999999/").json()
    assert resp["errors"] == {"__all__": ["Not found"]}
    assert resp["error"] == {"code": "not_found", "message": "Not found"}
    # A route that answered {"error": "<sentence>"} keeps the sentence, now as the message.
    body = rest.get("/smallstack/dashboards/api/boards/no-such/values/").json()
    assert body["error"]["code"] == "not_found" and body["errors"]["__all__"] == [body["error"]["message"]]


def test_a_browser_still_gets_its_html_404(admin):
    page = Client()
    page.force_login(admin)
    resp = page.get("/smallstack/no-such-page/", HTTP_ACCEPT="text/html")
    assert resp.status_code == 404 and resp["Content-Type"].startswith("text/html")


def _rpc(client, method, params=None, raw=None):
    body = raw if raw is not None else json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    return client.post("/mcp", body, content_type="application/json")


def _tool(client, name, **arguments):
    return _rpc(client, "tools/call", {"name": name, "arguments": arguments}).json()


def test_every_mcp_failure_carries_the_envelope(rest):
    # Tool refusals: the object, in the result.
    for where, out in (
        ("not found", _tool(rest, "get_dashboard", id=999999)),
        ("unknown argument", _tool(rest, "get_dashboard", id=1, nope=1)),
        ("wrong type", _tool(rest, "dashboard_add_card", dashboard="x", type="metric", w=2.5)),
        ("helper refusal", _tool(rest, "dashboard_add_card", dashboard="no-such", type="metric")),
    ):
        result = out["result"]
        assert result["isError"] is True, where
        _assert_envelope(json.loads(result["content"][0]["text"])["error"], where)
    # JSON-RPC errors: the same object, as error.data.
    for where, resp in (
        ("unknown tool", _rpc(rest, "tools/call", {"name": "no_such_tool", "arguments": {}})),
        ("unknown method", _rpc(rest, "no/such")),
        ("parse error", _rpc(rest, "", raw="{nope")),
        ("unauthenticated", _rpc(Client(), "tools/list")),
        ("resource not found", _rpc(rest, "resources/read", {"uri": "smallstack://nope"})),
    ):
        error = resp.json()["error"]
        assert isinstance(error["code"], int) and error["message"], where
        _assert_envelope(error["data"], where)
        assert error["data"]["message"] == error["message"]


def test_a_tool_that_refuses_with_a_bare_string_is_put_in_the_envelope(rest):
    from apps.mcp.server import tool

    @tool("env_bare_refusal", "Refuses with a bare string.", {"type": "object", "properties": {}})
    def _bare(args):
        return {"error": "the old way", "problems": ["one"]}

    result = _tool(rest, "env_bare_refusal")["result"]
    assert result["isError"] is True
    body = json.loads(result["content"][0]["text"])
    assert body["error"] == {"code": "invalid_argument", "message": "the old way", "problems": ["one"]}
    assert body["problems"] == ["one"]
