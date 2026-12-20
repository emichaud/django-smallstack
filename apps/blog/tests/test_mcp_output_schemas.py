"""The blog_* tools declare an outputSchema, and every success result meets it.

Each call goes through ``TOOL_HANDLERS`` — the registered (and, under test
settings, schema-validating) handler — so a result that drifts from its
TypedDict raises ``OutputSchemaMismatch`` here rather than being rejected by a
client's SDK in production. ``test_mcp_tools.py`` calls the ``do_*``
delegates directly and never meets the schema.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.blog.models import Post

pytestmark = pytest.mark.django_db

TOOLS = [
    "blog_draft_post",
    "blog_publish_post",
    "blog_unpublish_post",
    "blog_list_publishable_documents",
    "blog_publish_runbook_document",
    "blog_resync_post",
]


@pytest.fixture(autouse=True)
def _tools_registered():
    # An MCP test's clean_registry may have wiped the shared registry.
    from apps.blog.mcp_tools import register_blog_tools

    register_blog_tools()


@pytest.fixture
def runbook_doc(owner):
    from apps.runbook import service as runbook_service
    from apps.runbook.models import Document, Runbook

    rb = Runbook.objects.create(name="Ops", slug="ops", owner=owner)
    result = runbook_service.put_document(
        runbook=rb, key="failover", title="Failover", body="# Failover\n\nPromote.", actor=owner
    )
    return Document.objects.get(pk=result.id)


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


def test_drafting_and_publishing_meet_the_schema(blog, owner):
    # A fresh draft: published_at, source_* null — the nullable branches.
    draft = _call(owner, "blog_draft_post", {"blog": blog.slug, "title": "Agent post", "tags": ["ops"]})
    assert "error" not in draft
    assert draft["status"] == Post.Status.DRAFT and draft["published_at"] is None
    assert draft["source_document_uid"] is None and draft["tags"] == ["ops"]

    published = _call(owner, "blog_publish_post", {"post": draft["uid"]})
    assert published["status"] == Post.Status.PUBLISHED and published["published_at"]

    back = _call(owner, "blog_unpublish_post", {"post": str(draft["id"])})
    assert back["status"] == Post.Status.DRAFT


def test_the_runbook_bridge_meets_the_schema(blog, owner, runbook_doc):
    listed = _call(owner, "blog_list_publishable_documents", {})
    assert [d["uid"] for d in listed["results"]] == [str(runbook_doc.uid)]
    assert listed["results"][0]["runbook"] == "ops"

    post = _call(owner, "blog_publish_runbook_document", {"document": str(runbook_doc.uid), "blog": blog.slug})
    assert "error" not in post and post["source_document_uid"] == str(runbook_doc.uid)
    assert isinstance(post["source_version"], int)

    resynced = _call(owner, "blog_resync_post", {"post": post["uid"]})
    assert "error" not in resynced and resynced["uid"] == post["uid"]


def test_a_refusal_is_a_tool_error_with_a_code(other_blog, owner):
    result = _call(owner, "blog_draft_post", {"blog": other_blog.slug, "title": "Intrusion"})
    assert result["error"]["code"] == "not_found"
    assert result["error"]["message"]
