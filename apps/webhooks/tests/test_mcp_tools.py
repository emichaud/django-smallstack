"""The custom webhook MCP tools (test_webhook / replay_delivery / summary_deliveries).

We drive the inner functions directly (the tool entry points are trivial
pass-throughs that unpack args), plus one entry-point smoke test.
"""

from __future__ import annotations

from unittest import mock

import pytest
from django.contrib.auth import get_user_model

from apps.webhooks import mcp_tools
from apps.webhooks.models import WebhookDelivery, WebhookEndpoint

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_real_enqueue():
    with mock.patch("apps.webhooks.services._enqueue_delivery") as m:
        yield m


def test_registered_in_tool_registry():
    from apps.mcp.server import TOOL_REGISTRY

    for name in ("test_webhook", "replay_delivery", "summary_deliveries"):
        assert name in TOOL_REGISTRY
    # the imperative tools must be write + staff-gated
    assert TOOL_REGISTRY["test_webhook"].write is True
    assert TOOL_REGISTRY["test_webhook"].requires_access == "staff"


def test_summary_counts_by_status():
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x")
    WebhookDelivery.objects.create(endpoint=ep, event_type="t", payload={}, status="success")
    WebhookDelivery.objects.create(endpoint=ep, event_type="t", payload={}, status="dead")
    out = mcp_tools._summary()
    assert out["endpoints_total"] == 1
    assert out["deliveries"]["success"] == 1
    assert out["deliveries"]["dead"] == 1


def test_test_webhook_creates_delivery(no_real_enqueue):
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x")
    out = mcp_tools._test_webhook(ep.pk)
    assert out["queued"] is True
    d = WebhookDelivery.objects.get(pk=out["delivery_id"])
    assert d.event_type == "webhooks.test.ping"
    no_real_enqueue.assert_called_once_with(d.pk)


def test_test_webhook_unknown_endpoint():
    assert mcp_tools._test_webhook(999999) == {"error": {"code": "not_found", "message": "endpoint 999999 not found"}}


def test_replay_clones(no_real_enqueue):
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x")
    orig = WebhookDelivery.objects.create(endpoint=ep, event_type="a.b.c", payload={"x": 1}, status="dead")
    out = mcp_tools._replay(orig.pk)
    replay = WebhookDelivery.objects.get(pk=out["delivery_id"])
    assert replay.pk != orig.pk
    assert replay.payload == {"x": 1}


def test_tool_entry_point_runs(no_real_enqueue):
    """The registered tool entry point returns the summary directly."""
    out = mcp_tools.summary_deliveries({})
    assert "deliveries" in out


# --- Through the registered handlers ------------------------------------------
# TOOL_HANDLERS holds the schema-validating wrapper (MCP_VALIDATE_OUTPUT_SCHEMAS
# under test settings), so these calls prove each tool's outputSchema; the
# module-level functions above are the unwrapped originals.


def run_tool(name, args):
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context

    staff, _ = get_user_model().objects.get_or_create(username="wh-staff", defaults={"is_staff": True})
    token = set_context(ToolContext(user=staff, token=None))
    try:
        return TOOL_HANDLERS[name](args)
    finally:
        reset_context(token)


def test_every_custom_tool_declares_an_output_schema():
    from apps.mcp.server import TOOL_REGISTRY

    for name in ("summary_deliveries", "test_webhook", "replay_delivery", "replay_dead_deliveries"):
        assert TOOL_REGISTRY[name].output_schema, name


def test_summary_handler_matches_its_schema():
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x")
    WebhookDelivery.objects.create(endpoint=ep, event_type="t", payload={}, status="dead")
    out = run_tool("summary_deliveries", {})
    assert out["endpoints_total"] == 1 and out["deliveries"] == {"dead": 1}


@pytest.mark.parametrize("enabled", [True, False])
def test_test_webhook_handler_matches_its_schema(enabled):
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x", enabled=enabled)
    out = run_tool("test_webhook", {"endpoint_id": ep.pk})
    assert out["queued"] is True and out["endpoint"] == "e"
    assert ("note" in out) is (not enabled)


def test_test_webhook_handler_refuses_an_unknown_endpoint():
    out = run_tool("test_webhook", {"endpoint_id": 999999})
    # a refusal: never checked against the schema
    assert out["error"] == {"code": "not_found", "message": "endpoint 999999 not found"}


def test_replay_delivery_handler_refuses_an_unknown_delivery():
    out = run_tool("replay_delivery", {"delivery_id": 999999})
    assert out["error"] == {"code": "not_found", "message": "delivery 999999 not found"}


@pytest.mark.parametrize("enabled", [True, False])
def test_replay_delivery_handler_matches_its_schema(enabled):
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x", enabled=enabled)
    orig = WebhookDelivery.objects.create(endpoint=ep, event_type="a.b.c", payload={"x": 1}, status="dead")
    out = run_tool("replay_delivery", {"delivery_id": orig.pk})
    assert out["replayed_from"] == orig.pk and out["delivery_id"] != orig.pk
    assert ("note" in out) is (not enabled)


def test_replay_dead_deliveries_handler_matches_its_schema():
    ep = WebhookEndpoint.objects.create(name="e", target_url="https://hooks.example.com/x")
    WebhookDelivery.objects.create(endpoint=ep, event_type="a", payload={}, status="dead")
    WebhookDelivery.objects.create(endpoint=ep, event_type="b", payload={}, status="success")
    out = run_tool("replay_dead_deliveries", {"endpoint_id": ep.pk})
    assert out["queued"] == 1 and len(out["delivery_ids"]) == 1
    assert run_tool("replay_dead_deliveries", {"endpoint_id": 999999}) == {"queued": 0, "delivery_ids": []}
