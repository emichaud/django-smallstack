"""MCP Apps plumbing at the layer it lives: tool ``_meta`` + ui:// resources.

Independent of any app's view (approvals' card is covered in its own suite),
so a project that removes an app still has these guarantees tested.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.mcp.server import (
    MCP_APP_MIME_TYPE,
    clear_registry_for_tests,
    register_ui_resource,
    tool,
    ui_meta,
)
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_registry():
    clear_registry_for_tests()
    yield
    clear_registry_for_tests()


def _rpc(method: str, params: dict[str, Any] | None = None, *, auth: bool = True) -> Any:
    extra: dict[str, Any] = {}
    if auth:
        user, _ = get_user_model().objects.get_or_create(username="u", defaults={"is_staff": True})
        _, raw = APIToken.create_token(user=user, name="t")
        extra["HTTP_AUTHORIZATION"] = f"Bearer {raw}"
    return Client().post(
        "/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
        content_type="application/json",
        HTTP_HOST="localhost",
        **extra,
    )


def test_ui_resources_must_use_the_ui_scheme():
    with pytest.raises(ValueError):
        register_ui_resource("https://example.com/x", "x", "x", lambda: "")


def test_ui_meta_shape():
    assert ui_meta("ui://a/b") == {"ui": {"resourceUri": "ui://a/b"}, "ui/resourceUri": "ui://a/b"}
    assert ui_meta("ui://a/b", visibility=["app"])["ui"]["visibility"] == ["app"]


def test_registered_view_round_trips_through_list_and_read():
    register_ui_resource("ui://t/view", "View", "A test view", lambda: "<p>hi</p>", ui={"prefersBorder": False})

    # Anonymous probes still succeed, with nothing in them.
    assert _rpc("resources/list", auth=False).json()["result"] == {"resources": []}

    listed = _rpc("resources/list").json()["result"]["resources"]
    assert listed == [
        {"uri": "ui://t/view", "name": "View", "description": "A test view", "mimeType": MCP_APP_MIME_TYPE}
    ]

    content = _rpc("resources/read", {"uri": "ui://t/view"}).json()["result"]["contents"][0]
    assert content == {
        "uri": "ui://t/view",
        "mimeType": MCP_APP_MIME_TYPE,
        "text": "<p>hi</p>",
        "_meta": {"ui": {"prefersBorder": False}},
    }


def test_tool_meta_is_emitted_and_dict_results_are_structured():
    @tool("with_view", "Has a view.", meta=ui_meta("ui://t/view"))
    def with_view(args: dict) -> dict:
        return {"n": 1}

    @tool("plain_list", "Returns a list.")
    def plain_list(args: dict) -> list:
        return [1, 2]

    tools = {t["name"]: t for t in _rpc("tools/list").json()["result"]["tools"]}
    assert tools["with_view"]["_meta"]["ui"]["resourceUri"] == "ui://t/view"
    assert "_meta" not in tools["plain_list"]

    result = _rpc("tools/call", {"name": "with_view", "arguments": {}}).json()["result"]
    assert result["structuredContent"] == {"n": 1}
    # structuredContent must be an object; a non-dict result keeps text only.
    result = _rpc("tools/call", {"name": "plain_list", "arguments": {}}).json()["result"]
    assert "structuredContent" not in result
