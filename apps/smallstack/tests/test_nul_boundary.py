"""A NUL character is refused at the boundary, on every route and every tool (evaluation 56, P1-1 … P1-4, P1-14).

Postgres can't store ``\\x00``: a search, a filter, a lookup or a write carrying
one raised ``DataError``, so on Postgres a request answered 500 (MCP: ``-32603``
naming the database error) where SQLite answered 200. The refusal is now one
check where values come in (``apps.smallstack.nul_guard``), so these hold on
both engines, and on Postgres they failed before it:

* every parameterless route, asked with a NUL in ``?q=`` and ``?search=``,
  answers 400 (the JSON envelope on an API route), never 5xx;
* every MCP tool, called with a NUL in a string argument, refuses with
  ``invalid_argument``, never a JSON-RPC error;
* the anonymous token endpoint refuses before axes looks the username up;
* a NUL in a JSON body, or in JSON sent as a form field's text, is refused;
* a request with a NUL in its path is still in the request log.
"""

from __future__ import annotations

import json
import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver

from apps.smallstack.authorization import is_api_route
from apps.smallstack.models import APIToken
from apps.smallstack.nul_guard import _checks_own_values

pytestmark = pytest.mark.django_db

NUL = "a\x00b"


def _parameterless_routes() -> list[str]:
    found: list[str] = []

    def walk(patterns, prefix: str) -> None:
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                raw = prefix + str(p.pattern)
                if raw.startswith("^") or "(?P" in raw or "\\" in raw or "<" in raw:
                    continue
                found.append("/" + raw)

    walk(get_resolver().url_patterns, "")
    return sorted(set(found))


@pytest.fixture
def admin():
    return get_user_model().objects.create_superuser("nul-admin", "nul@example.com", "pw")


@pytest.fixture
def bearer(admin) -> str:
    return "Bearer " + APIToken.create_token(user=admin, name="nul", access_level="staff")[1]


def test_every_route_refuses_a_nul_in_its_search_and_filter_parameters(admin, bearer):
    from django.urls import resolve

    session = Client(raise_request_exception=False)
    session.force_login(admin)
    token = Client(headers={"authorization": bearer}, raise_request_exception=False)
    wrong = []
    routes = _parameterless_routes()
    assert len(routes) > 100
    for path in routes:
        if path == "/health/":
            continue  # answered by HealthCheckMiddleware first; it reads no parameter
        func = resolve(path).func
        if _checks_own_values(func):
            continue  # MCP and OAuth refuse it themselves, in JSON-RPC / RFC 6749 shape (tested there)
        api = is_api_route(func)
        client = token if api else session
        resp = client.get(path, {"q": NUL, "search": NUL})
        if resp.status_code != 400:
            wrong.append(f"{path}: {resp.status_code}")
            continue
        if api:
            body = resp.json()
            if body.get("error", {}).get("code") != "invalid_argument" or "NUL" not in body["error"]["message"]:
                wrong.append(f"{path}: {body}")
    assert not wrong, wrong


@pytest.mark.parametrize(
    "path",
    [
        "/smallstack/blog/posts/",
        "/smallstack/manage/users/",
        "/smallstack/activity/requests/",
    ],
)
def test_a_page_answers_the_400_page(admin, path):
    client = Client(raise_request_exception=False)
    client.force_login(admin)
    resp = client.get(path, {"q": NUL})
    assert resp.status_code == 400
    assert b"Bad Request" in resp.content


def test_a_nul_in_a_parameter_name_or_path_segment_is_refused(bearer):
    client = Client(headers={"authorization": bearer}, raise_request_exception=False)
    assert client.get("/smallstack/api/blog/posts/", {NUL: "x"}).status_code == 400
    assert client.get("/smallstack/api/access/users/a%00b/").status_code == 400


def test_the_token_endpoint_refuses_before_axes_looks(db):
    from axes.models import AccessAttempt

    resp = Client(raise_request_exception=False).post(
        "/api/auth/token/", data=json.dumps({"username": NUL, "password": "x"}), content_type="application/json"
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_argument"
    assert not AccessAttempt.objects.exists()


def test_the_login_form_refuses_before_axes_looks(db):
    from axes.models import AccessAttempt

    resp = Client(raise_request_exception=False).post("/accounts/login/", {"username": NUL, "password": "x"})
    assert resp.status_code == 400
    assert not AccessAttempt.objects.exists()


def test_a_nul_in_a_json_body_is_refused_and_nothing_is_written(bearer):
    from apps.webhooks.models import WebhookEndpoint

    client = Client(headers={"authorization": bearer}, raise_request_exception=False)
    for headers in ({"X-k": NUL}, {NUL: "v"}):
        resp = client.post(
            "/smallstack/api/webhooks/endpoints/",
            data=json.dumps({"name": "nul hook", "target_url": "https://example.com/h", "headers": headers}),
            content_type="application/json",
        )
        assert resp.status_code == 400, resp.content
        assert resp.json()["error"]["code"] == "invalid_argument"
    # JSON sent as a string (a JSON field's text) that decodes to a NUL
    resp = client.post(
        "/smallstack/api/webhooks/endpoints/",
        data=json.dumps({"name": "nul hook", "target_url": "https://example.com/h", "headers": '{"k": "\\u0000"}'}),
        content_type="application/json",
    )
    assert resp.status_code == 400, resp.content
    assert not WebhookEndpoint.objects.filter(name="nul hook").exists()


def test_json_text_in_a_form_field_that_decodes_to_a_nul_is_refused(admin):
    client = Client(raise_request_exception=False)
    client.force_login(admin)
    resp = client.post("/smallstack/webhooks/endpoints/new/", {"name": "x", "headers": '{"k": "\\u0000"}'})
    assert resp.status_code == 400
    # text that merely mentions the escape is not JSON, and passes the guard
    from apps.smallstack.nul_guard import find_nul

    assert find_nul("write \\u0000 for NUL") is None
    assert find_nul({"a": ["ok", {"b": "x\x00"}]}) == "a[1].b"


def test_a_request_with_a_nul_in_its_path_is_logged(db):
    from apps.activity.models import RequestLog

    resp = Client(raise_request_exception=False).get("/blog/p1%00probe/")
    assert resp.status_code in (400, 404)
    row = RequestLog.objects.get(path__startswith="/blog/p1")
    assert row.path == "/blog/p1\\x00probe/"


def test_a_cookie_holding_a_nul_is_dropped_before_the_session_reads_it(db):
    client = Client(raise_request_exception=False)
    client.cookies["sessionid"] = "abcdefgh\x00ijklmnop"
    assert client.get("/smallstack/help/").status_code < 500


# ---- MCP ---------------------------------------------------------------------


def _rpc(bearer: str, method: str, params: dict) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    resp = Client(raise_request_exception=False).post(
        "/mcp", data=json.dumps(body), content_type="application/json", HTTP_AUTHORIZATION=bearer
    )
    return resp.json()


def _tools_with_a_string_argument(bearer: str) -> list[tuple[str, str]]:
    tools = _rpc(bearer, "tools/list", {})["result"]["tools"]
    out = []
    for tool in tools:
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for name, prop in props.items():
            kinds = prop.get("type")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            if "string" in kinds and "enum" not in prop:
                out.append((tool["name"], name))
                break
    return out


def test_every_mcp_tool_refuses_a_nul_argument(bearer):
    calls = _tools_with_a_string_argument(bearer)
    assert len(calls) > 50
    wrong = []
    for tool, arg in calls:
        answer = _rpc(bearer, "tools/call", {"name": tool, "arguments": {arg: NUL}})
        if "error" in answer:
            wrong.append(f"{tool}.{arg}: JSON-RPC {answer['error']}")
            continue
        result = answer["result"]
        refusal = json.loads(result["content"][0]["text"]).get("error") if result.get("isError") else None
        if not refusal or refusal.get("code") != "invalid_argument":
            wrong.append(f"{tool}.{arg}: {result}")
    assert not wrong, wrong


def test_a_nul_nested_in_an_mcp_argument_is_refused(bearer):
    answer = _rpc(bearer, "tools/call", {"name": "create_webhook", "arguments": {"headers": {"k": NUL}}})
    text = json.loads(answer["result"]["content"][0]["text"])
    assert text["error"]["code"] == "invalid_argument"
    assert re.search(r"headers\.k", text["error"]["message"])


def test_an_mcp_internal_error_never_echoes_the_exception_text(bearer, monkeypatch):
    from apps.mcp import server

    name = next(n for n in server.TOOL_HANDLERS if n == "list_dashboards")

    def boom(_args):
        raise RuntimeError("SELECT secret FROM somewhere")

    monkeypatch.setitem(server.TOOL_HANDLERS, name, boom)
    answer = _rpc(bearer, "tools/call", {"name": name, "arguments": {}})
    assert answer["error"]["code"] == -32603
    assert "SELECT" not in answer["error"]["message"]
    assert "RuntimeError" in answer["error"]["message"]
