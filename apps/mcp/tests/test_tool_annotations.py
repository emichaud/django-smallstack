"""T3-10 (minors-notes C2-5): every tool in tools/list carries MCP
``annotations``, so a host can auto-approve the reads and ask before the rest.
A tool that writes nothing says ``readOnlyHint: true``; one that writes says
``readOnlyHint: false`` and whether it is destructive and idempotent. Driven
through /mcp as a superuser, who sees every tool."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.mcp.server import TOOL_REGISTRY, tool_annotations
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db


def _tools_list() -> list[dict]:
    admin = get_user_model().objects.create_superuser("c25-admin", "c25@example.com", "pw-123456")
    _token, raw = APIToken.create_token(user=admin, name="c25", access_level="auth")
    resp = Client(SERVER_NAME="localhost").post(
        "/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
        HTTP_HOST="localhost",
    )
    return resp.json()["result"]["tools"]


def test_every_listed_tool_carries_annotations_matching_what_it_does():
    tools = _tools_list()
    assert len(tools) > 50
    for entry in tools:
        notes = entry.get("annotations")
        assert isinstance(notes, dict), entry["name"]
        writes = TOOL_REGISTRY[entry["name"]].write
        assert notes["readOnlyHint"] is (not writes), entry["name"]
        if writes:
            assert isinstance(notes["destructiveHint"], bool), entry["name"]
        else:
            assert "destructiveHint" not in notes and "idempotentHint" not in notes, entry["name"]


def test_the_generated_tools_say_what_kind_of_write_they_are():
    notes = {t["name"]: t["annotations"] for t in _tools_list()}
    assert notes["get_blog_post"] == {"readOnlyHint": True}
    assert notes["list_blog_posts"] == {"readOnlyHint": True}
    assert notes["create_blog_post"] == {"readOnlyHint": False, "destructiveHint": False}
    # Not idempotent: each update moves updated_at and fires the "updated" webhook.
    assert notes["update_blog_post"] == {"readOnlyHint": False, "destructiveHint": True}
    assert notes["delete_blog_post"] == {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True}
    # A custom write tool that says nothing more is taken as the spec's default: destructive.
    assert notes["blog_publish_post"]["readOnlyHint"] is False
    assert notes["blog_publish_post"]["destructiveHint"] is True


def test_a_tool_may_state_its_own_hints_and_cannot_claim_read_only_while_writing():
    from apps.mcp.server import ToolDef

    added = ToolDef(name="x_add", description="", write=True, annotations={"destructiveHint": False})
    assert tool_annotations(added) == {"readOnlyHint": False, "destructiveHint": False}
    lying = ToolDef(name="x_lie", description="", write=True, annotations={"readOnlyHint": True})
    assert tool_annotations(lying)["readOnlyHint"] is False
