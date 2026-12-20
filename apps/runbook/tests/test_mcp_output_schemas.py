"""The runbook_* tools declare an outputSchema, and every success result meets it.

Each call goes through ``TOOL_HANDLERS`` — the registered (and, under test
settings, schema-validating) handler — so a result that drifts from its
TypedDict raises ``OutputSchemaMismatch`` here rather than being rejected by a
client's SDK in production. The ``do_*`` tests elsewhere call the delegates
directly and never meet the schema.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth import get_user_model

from apps.runbook.models import Runbook

pytestmark = pytest.mark.django_db

TOOLS = [
    "runbook_list_documents",
    "runbook_get_document",
    "runbook_put_document",
    "runbook_append_document",
    "runbook_move_document",
    "runbook_delete_document",
]


@pytest.fixture(autouse=True)
def _isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def staff(db):
    return get_user_model().objects.create_user("schema-staff", password="p", is_staff=True)


@pytest.fixture
def runbooks(db):
    return (
        Runbook.objects.create(name="Ops", slug="ops"),
        Runbook.objects.create(name="Archive", slug="archive"),
    )


def _call(user: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context

    token = set_context(ToolContext(user=user, token=None))
    try:
        return TOOL_HANDLERS[name](args)
    finally:
        reset_context(token)


@pytest.mark.parametrize("name", TOOLS)
def test_each_tool_declares_an_output_schema(name):
    from apps.mcp.server import TOOL_HANDLERS, TOOL_REGISTRY

    schema = TOOL_REGISTRY[name].output_schema
    assert schema is not None and schema["type"] == "object"
    # Validation on: the calls below are checked against that schema.
    assert getattr(TOOL_HANDLERS[name], "__wrapped_output_schema__", None) == schema


def test_every_tool_succeeds_against_its_schema(staff, runbooks):
    put = _call(
        staff, "runbook_put_document", {"runbook": "ops", "key": "failover", "body": "# Failover", "title": "Failover"}
    )
    assert "error" not in put and put["version"] == 1 and put["runbook"] == "ops"

    appended = _call(staff, "runbook_append_document", {"runbook": "ops", "key": "failover", "body": "More."})
    assert "error" not in appended and appended["key"] == "failover"

    got = _call(staff, "runbook_get_document", {"runbook": "ops", "key": "failover"})
    assert "error" not in got and "More." in (got["content_markdown"] or "")

    listed = _call(staff, "runbook_list_documents", {"runbook": "ops"})
    assert [d["key"] for d in listed["results"]] == ["failover"]

    # Detaching makes runbook and key null: the nullable branch of the schema.
    moved = _call(staff, "runbook_move_document", {"uid": put["uid"]})
    assert "error" not in moved and moved["runbook"] is None and moved["uid"] == put["uid"]
    assert _call(staff, "runbook_get_document", {"uid": put["uid"]})["runbook"] is None

    deleted = _call(staff, "runbook_delete_document", {"uid": put["uid"]})
    assert deleted == {"deleted": True, "force": False}


def test_a_refusal_is_a_tool_error_with_a_code(staff, runbooks):
    result = _call(staff, "runbook_get_document", {"runbook": "ops", "key": "missing"})
    assert result["error"]["code"] == "not_found"
    assert result["error"]["message"]
