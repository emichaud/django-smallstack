"""A scoped dataset doesn't exist for anyone outside its scope, on any
surface: its MCP query tool (tools/list, the unknown-tool hint, a call, the
MCP admin pages) and its browse page answer as for a key nobody declared
(evaluation 56, T2-1 and T2-2)."""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.activity.models import RequestLog
from apps.datasets import registry
from apps.datasets.mcp_tools import register_dataset_tools
from apps.datasets.registry import DatasetDef
from apps.smallstack import scopes
from apps.smallstack.models import APIToken
from apps.smallstack.scopes import set_scope_policy

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture(autouse=True)
def scoped(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("red", "blue"):
        dfn = DatasetDef(
            key=f"x_{name}_orders",
            label=f"{name.title()} Orders",
            fn=lambda: RequestLog.objects.all(),
            columns=["path", "method"],
            access="auth",
            enable_mcp=True,
            mcp_access="readonly",
            scope=name,
        )
        monkeypatch.setitem(registry._dataset_registry, dfn.key, dfn)
        register_dataset_tools(only_def=dfn)
    monkeypatch.setattr(scopes, "_policy", None)
    set_scope_policy(lambda u: None if u.is_superuser else frozenset({u.get_username().split("-")[0]}))
    yield
    set_scope_policy(None)


@pytest.fixture
def red() -> Any:
    return User.objects.create_user("red-staff", password="x", is_staff=True)


def rpc(user: Any, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    _obj, raw = APIToken.create_token(user=user, name="x", access_level="staff")
    client = Client(SERVER_NAME="localhost", headers={"authorization": f"Bearer {raw}"})
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json.dumps(body), content_type="application/json").json()


def test_tools_list_hides_another_scopes_query_tool(red: Any) -> None:
    names = {t["name"] for t in rpc(red, "tools/list")["result"]["tools"]}
    assert "query_dataset_x_red_orders" in names
    assert "query_dataset_x_blue_orders" not in names
    admin = User.objects.create_superuser("admin-x", password="x")
    assert "query_dataset_x_blue_orders" in {t["name"] for t in rpc(admin, "tools/list")["result"]["tools"]}


def test_the_unknown_tool_hint_never_suggests_another_scopes_tool(red: Any) -> None:
    reply = rpc(red, "tools/call", {"name": "query_dataset_x_nope_orders", "arguments": {}})
    assert "x_blue_orders" not in reply["error"]["message"]
    assert "x_red_orders" in reply["error"]["message"]


def _as_if_unregistered(user: Any, name: str) -> str:
    """The answer for a name nobody registered: its hint drawn only from the
    caller's own tools/list (other tests leave tools registered, so two different
    missing names can be close to different leftovers)."""
    names = [t["name"] for t in rpc(user, "tools/list")["result"]["tools"]]
    close = difflib.get_close_matches(name, names, n=3)
    return f"Unknown tool: {name}" + (f"; did you mean {', '.join(close)}?" if close else "; tools/list has them all")


def test_calling_another_scopes_tool_answers_as_an_unknown_tool(red: Any) -> None:
    for name in ("query_dataset_x_blue_orders", "query_dataset_x_bluf_orders"):
        reply = rpc(red, "tools/call", {"name": name, "arguments": {}})
        assert reply["error"]["code"] == -32601
        assert reply["error"]["message"] == _as_if_unregistered(red, name)


def test_mcp_admin_pages_hide_another_scopes_tool(red: Any) -> None:
    web = Client(SERVER_NAME="localhost")
    web.force_login(red)
    page = web.get("/smallstack/mcp/tools/")
    assert page.status_code == 200
    assert b"query_dataset_x_red_orders" in page.content
    assert b"query_dataset_x_blue_orders" not in page.content
    assert web.get("/smallstack/mcp/tools/query_dataset_x_blue_orders/").status_code == 404


def test_browse_page_answers_another_scopes_key_as_missing(red: Any) -> None:
    web = Client(SERVER_NAME="localhost")
    web.force_login(red)
    blue = web.get("/smallstack/datasets/browse/x_blue_orders/")
    missing = web.get("/smallstack/datasets/browse/x_nope_orders/")
    assert blue.status_code == missing.status_code == 404
    assert blue.content.replace(b"x_blue_orders", b"K") == missing.content.replace(b"x_nope_orders", b"K")
    assert web.get("/smallstack/datasets/browse/x_red_orders/").status_code == 200
