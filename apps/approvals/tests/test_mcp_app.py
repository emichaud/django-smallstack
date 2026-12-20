"""The approval decision card as an MCP App — over the real /mcp endpoint.

Covers the generic MCP Apps plumbing in apps/mcp (tool ``_meta``, ui://
resources, ``structuredContent``) through its first user, ``review_approvals``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.test import Client

from apps.approvals import services
from apps.approvals.mcp_tools import REVIEW_APP_URI
from apps.mcp.server import MCP_APP_MIME_TYPE
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db


def _rpc(method: str, params: dict[str, Any] | None = None, *, user: Any = None, access: str = "staff") -> Any:
    extra: dict[str, Any] = {}
    if user is not None:
        _, raw = APIToken.create_token(user=user, name="t", access_level=access)
        extra["HTTP_AUTHORIZATION"] = f"Bearer {raw}"
    return Client().post(
        "/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
        content_type="application/json",
        HTTP_HOST="localhost",
        **extra,
    )


def _call(name: str, args: dict[str, Any], *, user: Any, access: str = "staff") -> dict[str, Any]:
    resp = _rpc("tools/call", {"name": name, "arguments": args}, user=user, access=access)
    assert resp.status_code == 200, resp.content
    return resp.json()["result"]


def _file(actor: Any, **kwargs: Any) -> Any:
    defaults = {"kind": "test.sample", "title": "Ship the release"}
    defaults.update(kwargs)
    return services.request_approval(actor=actor, **defaults)


# --- the plumbing: tool _meta + ui:// resources ------------------------------


def test_tools_list_links_review_approvals_to_its_card(staff):
    tools = {t["name"]: t for t in _rpc("tools/list", user=staff).json()["result"]["tools"]}
    meta = tools["review_approvals"]["_meta"]
    assert meta["ui"]["resourceUri"] == REVIEW_APP_URI
    assert meta["ui/resourceUri"] == REVIEW_APP_URI  # early-draft hosts
    # A tool without a view carries no _meta at all.
    assert "_meta" not in tools["request_approval"]


def test_resources_list_names_the_card(staff):
    resources = _rpc("resources/list", user=staff).json()["result"]["resources"]
    card = next(r for r in resources if r["uri"] == REVIEW_APP_URI)
    assert card["mimeType"] == MCP_APP_MIME_TYPE


def test_resources_read_requires_auth():
    resp = _rpc("resources/read", {"uri": REVIEW_APP_URI})
    assert resp.status_code == 401


def test_resources_read_returns_a_self_contained_page(staff):
    content = _rpc("resources/read", {"uri": REVIEW_APP_URI}, user=staff).json()["result"]["contents"][0]
    assert content["uri"] == REVIEW_APP_URI
    assert content["mimeType"] == MCP_APP_MIME_TYPE
    html = content["text"]
    assert html.startswith("<!doctype html>")
    assert "ui/initialize" in html and "decide_approval" in html  # the script is inlined
    assert "--ss-card" in html  # and the stylesheet
    assert "{css}" not in html and "{js}" not in html  # no placeholder left behind
    # Agent-written text reaches the DOM through textContent only.
    assert "innerHTML" not in html


def test_resources_read_unknown_uri_is_not_found(staff):
    error = _rpc("resources/read", {"uri": "ui://nope"}, user=staff).json()["error"]
    assert error["code"] == -32002


def test_tool_results_carry_structured_content(staff, sample_kind):
    result = _call("review_approvals", {}, user=staff)
    assert result["structuredContent"] == json.loads(result["content"][0]["text"])


# --- review_approvals: what the card shows -----------------------------------


def test_decider_sees_what_is_waiting_on_them(staff, requester, sample_kind):
    req = _file(requester)
    data = _call("review_approvals", {}, user=staff)["structuredContent"]
    assert data["count"] == 1
    entry = data["requests"][0]
    assert entry["id"] == req.pk
    assert entry["can_decide"] is True
    assert entry["refusal"] == ""
    assert entry["kind_label"] == "Sample approval"
    assert entry["requested_by"] == "requester"
    assert entry["url"] == f"http://localhost/smallstack/approvals/requests/{req.pk}/"


def test_requester_is_not_shown_their_own_request_as_decidable(requester, sample_kind):
    """No self-approval: the chat that filed a request cannot approve it."""
    req = _file(requester)
    data = _call("review_approvals", {}, user=requester, access="auth")["structuredContent"]
    assert data["count"] == 0

    one = _call("review_approvals", {"id": req.pk}, user=requester, access="auth")["structuredContent"]
    entry = one["requests"][0]
    assert entry["can_decide"] is False
    assert "someone else decides" in entry["refusal"]


def test_non_staff_assignee_sees_only_their_assignment(requester, assignee, bystander, sample_kind):
    mine = _file(requester, title="For the assignee", assignees=[assignee])
    _file(requester, title="Unassigned: staff decides")

    data = _call("review_approvals", {}, user=assignee, access="auth")["structuredContent"]
    assert [e["id"] for e in data["requests"]] == [mine.pk]

    assert _call("review_approvals", {}, user=bystander, access="auth")["structuredContent"]["count"] == 0


def test_an_invisible_id_is_not_found(requester, bystander, sample_kind):
    req = _file(requester)
    result = _call("review_approvals", {"id": req.pk}, user=bystander, access="auth")
    assert result["isError"] is True
    # review_approvals declares an outputSchema, so a refusal goes as text only:
    # the TypeScript SDK would validate it against the success schema and throw.
    assert "structuredContent" not in result
    assert json.loads(result["content"][0]["text"])["error"]["code"] == "not_found"


def test_decided_requests_leave_the_queue_but_stay_reviewable_by_id(staff, requester, sample_kind):
    req = _file(requester)
    # What the card's Approve button sends, through the host, to /mcp.
    decided = _call("decide_approval", {"id": req.pk, "approved": True, "note": "ok"}, user=staff)
    assert decided["isError"] is False
    assert decided["structuredContent"]["status"] == "approved"

    assert _call("review_approvals", {}, user=staff)["structuredContent"]["count"] == 0
    entry = _call("review_approvals", {"id": req.pk}, user=staff)["structuredContent"]["requests"][0]
    assert entry["status"] == "approved"
    assert entry["can_decide"] is False
    assert entry["decided_by"] == "staff"
