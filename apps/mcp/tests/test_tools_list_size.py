"""tools/list says each thing once (OPS27).

A superuser's tools/list was ~275 KB for 115 tools on a seeded base (318 KB
for ~140 on a bigger project): every generated model's row was described field
by field in the outputSchema of list_, get_, create_ and update_ alike (half
the payload), its whole ``mcp_description`` was in all five of its tools, and
the JSON-RPC body carried json.dumps' spaces. Now get_<x> carries the row's
field descriptions and the full model description; list_/create_/update_ name
the fields and point at it; list_/delete_ give the description's first
sentence. Nothing an agent reads is lost: every field description is still in
the list, once.
"""

from __future__ import annotations

import json
import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db


@pytest.fixture
def tools_list():
    admin = get_user_model().objects.create_superuser("tl-admin", "tl@example.com", "pw")
    raw = APIToken.create_token(admin, name="tl", access_level="auth")[1]
    client = Client(headers={"authorization": f"Bearer {raw}"})
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    return client.post("/mcp", body, content_type="application/json")


def _field_descriptions(schema) -> list[str]:
    row = schema or {}
    if "results" in row.get("properties", {}):
        row = row["properties"]["results"]["items"]
    return [p["description"] for p in row.get("properties", {}).values() if isinstance(p, dict) and "description" in p]


def test_a_rows_fields_are_described_once_on_its_get_tool(tools_list):
    tools = {t["name"]: t for t in tools_list.json()["result"]["tools"]}
    checked = 0
    for name, tool in tools.items():
        if not name.startswith("get_") or "outputSchema" not in tool:
            continue
        singular = name[len("get_") :]
        described = _field_descriptions(tool["outputSchema"])
        for verb in ("create_", "update_"):
            other = tools.get(f"{verb}{singular}")
            if other is None or "outputSchema" not in other:
                continue
            checked += 1
            assert not _field_descriptions(other["outputSchema"]), f"{verb}{singular} repeats {name}'s field docs"
            assert name in other["outputSchema"]["description"]
        assert described, f"{name} lost its field descriptions"
    assert checked >= 5


def test_list_and_delete_point_at_get_for_the_full_description(tools_list):
    tools = {t["name"]: t for t in tools_list.json()["result"]["tools"]}
    full = tools["get_metric"]["description"]
    assert "Fields: key (stable slug)" in full
    assert "Fields: key (stable slug)" in tools["create_metric"]["description"]
    for name in ("list_metrics", "delete_metric"):
        desc = tools[name]["description"]
        assert "Fields: key (stable slug)" not in desc and "get_metric describes it in full" in desc
    # Every pointer names a tool that is in the same list.
    for tool in tools.values():
        for ref in re.findall(r"\b(get_\w+) describes it in full", tool["description"]):
            assert ref in tools


def test_the_body_is_compact_and_within_budget(tools_list):
    raw = tools_list.content
    assert b'", "' not in raw[:2000] and b'": ' not in raw[:2000]
    tools = tools_list.json()["result"]["tools"]
    # Measured on this base: ~1.86 KB a tool (was ~2.39 KB). A regression back
    # toward repeating each row's docs on every tool trips this.
    assert len(raw) / len(tools) < 2100, f"{len(raw)} bytes for {len(tools)} tools"
