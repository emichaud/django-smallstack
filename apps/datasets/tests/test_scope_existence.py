"""A scoped dataset doesn't exist for anyone outside its scope, on any
surface: its MCP query tool (tools/list, the unknown-tool hint, a call, the
MCP admin pages) and its browse page answer as for a key nobody declared
(evaluation 56, T2-1 and T2-2)."""

from __future__ import annotations

import difflib
import json
import re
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


# --- every other per-person view of the registry (evaluation 56, G1-1) -------


def test_status_overview_lists_only_the_viewers_tools(red: Any) -> None:
    web = Client(SERVER_NAME="localhost")
    web.force_login(red)
    page = web.get("/smallstack/status/overview/")
    assert page.status_code == 200
    assert b"query_dataset_x_red_orders" in page.content
    assert b"query_dataset_x_blue_orders" not in page.content
    assert b"Blue Orders" not in page.content


def test_mcp_monitor_inventory_and_note_name_only_the_viewers_tools(red: Any) -> None:
    from apps.mcp.monitors import McpMonitor
    from apps.mcp.server import TOOL_REGISTRY, tools_for
    from apps.smallstack.monitors import monitor_inventory

    inv = monitor_inventory(McpMonitor(), red)
    labels = {item["label"] for item in inv["items"]}
    assert "query_dataset_x_red_orders" in labels and "query_dataset_x_blue_orders" not in labels
    assert inv["summary"] == f"{len(tools_for(red))} tools"
    # The recorded note is read by every staff member: it counts no tool that
    # exists only for some people.
    everyone = sum(1 for td in TOOL_REGISTRY.values() if td.exists_for is None)
    assert McpMonitor().check().note == f"{everyone} tools"


def test_site_monitor_picker_offers_only_the_viewers_tools(red: Any) -> None:
    web = Client(SERVER_NAME="localhost")
    web.force_login(red)
    page = web.get("/smallstack/status/site-monitors/new/")
    assert page.status_code == 200
    assert b"query_dataset_x_red_orders" in page.content
    assert b"query_dataset_x_blue_orders" not in page.content
    # Posting it anyway is the answer for a tool nobody registered.
    new = "/smallstack/status/site-monitors/new/"
    blue = web.post(new, {"surface": "mcp:query_dataset_x_blue_orders", "enabled": "on"})
    nope = web.post(new, {"surface": "mcp:query_dataset_x_bluf_orders", "enabled": "on"})
    assert blue.status_code == nope.status_code == 200

    def norm(body: bytes, key: bytes) -> bytes:
        body = re.sub(rb'name="csrfmiddlewaretoken" value="[^"]*"', b"", body.replace(key, b"K"))
        return re.sub(rb'"X-CSRFToken": "[^"]*"', b"", body)

    assert norm(blue.content, b"x_blue_orders") == norm(nope.content, b"x_bluf_orders")
    assert b"not one of the available choices" in blue.content


def test_tool_counts_are_the_viewers(red: Any) -> None:
    from apps.mcp.server import TOOL_REGISTRY, tools_for

    mine = len(tools_for(red))
    assert mine < len(TOOL_REGISTRY)
    web = Client(SERVER_NAME="localhost")
    web.force_login(red)
    health = web.get("/smallstack/mcp/")
    assert health.status_code == 200
    assert f"{mine} tools registered".encode() in health.content
    assert f"{len(TOOL_REGISTRY)} tools registered".encode() not in health.content
    widgets = web.get("/api/dashboard/widgets/").json()["widgets"]
    mcp = next(w for w in widgets if w["title"] == "MCP")
    assert mcp["data"]["tool_count"] == mine
    assert mcp["data"]["headline"] == f"{mine} tools"
    assert mcp["data"]["read_tool_count"] + mcp["data"]["write_tool_count"] == mine


# Modules that may read ``TOOL_REGISTRY`` directly, and why. Anything that renders
# tools to a person goes through ``tools_for(user)``; a new reader must be added
# here on purpose (G1-1).
_REGISTRY_READERS = {
    "apps/mcp/server.py": "defines it; tools_for() filters it",
    "apps/mcp/views.py": "tools/list and tools/call, filtered per caller with tool_exists_for",
    "apps/mcp/factory.py": "registration bookkeeping, no output",
    "apps/mcp/monitors.py": "inventory(user) uses tools_for; check() counts only tools for everyone",
    "apps/mcp/dashboard_widgets.py": "the viewer's tools_for; the registry only with no viewer",
    "apps/mcp/management/commands/mcp_doctor.py": "CLI (the local operator); the Health page passes its viewer",
    "apps/heartbeat/surfaces.py": "the picker passes its viewer; the orphan check needs every tool",
    "apps/search/management/commands/search_doctor.py": "CLI, search_* tools only",
}


def test_every_reader_of_the_tool_registry_is_known() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    readers = {
        str(path.relative_to(root))
        for path in (root / "apps").rglob("*.py")
        if "/tests/" not in str(path) and "TOOL_REGISTRY" in path.read_text(encoding="utf-8")
        and "/migrations/" not in str(path)
    }
    readers.discard("apps/search/mcp_tools.py")  # a docstring mention only
    assert readers <= set(_REGISTRY_READERS), sorted(readers - set(_REGISTRY_READERS))
