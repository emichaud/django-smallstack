"""The dashboards MCP tools declare their success shape as an outputSchema.

Under test settings every call through ``TOOL_HANDLERS`` is checked against
the tool's schema (MCP_VALIDATE_OUTPUT_SCHEMAS), so a call here with a success
result proves the schema; the rest of the suite proves the other tools'.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.entries import record_entry
from apps.dashboards.models import GoalList, Metric
from apps.mcp.server import TOOL_HANDLERS, TOOL_REGISTRY, VALIDATED_TOOLS, ToolContext, reset_context, set_context

pytestmark = pytest.mark.django_db

TOOLS = [
    "list_dashboard_components",
    "metric_preview",
    "metric_value",
    "metric_trend",
    "metric_usage",
    "goal_list_tracking",
    "goal_list_capture",
    "goal_list_history",
    "metric_record_value",
    "metric_delete_value",
    "metric_rows",
    "dashboard_snapshot",
    "dashboard_add_card",
    "dashboard_remove_card",
    "dashboard_update_card",
    "dashboard_share",
    "dashboard_set_picture",
    "card_preview",
    "playlist_slides",
    "goal_list_values",
    "goal_list_weeks",
    "goal_list_save_week",
    "goal_list_add_goal",
    "report_values",
]


@pytest.fixture
def staff() -> Any:
    return get_user_model().objects.create_user("schema-staff", password="x", is_staff=True)


def _call(user: Any, name: str, args: dict[str, Any]) -> Any:
    token = set_context(ToolContext(user=user, token=None))
    try:
        return TOOL_HANDLERS[name](args)
    finally:
        reset_context(token)


def _manual(key: str = "csat") -> Metric:
    m = Metric(key=key, name=key.title(), source="manual", agg="sum")
    m.save()
    return m


def _goal_list(staff: Any) -> GoalList:
    m = _manual()
    g = GoalList(
        name="Ops",
        slug="ops",
        created_by=staff,
        sections=[{"title": "All", "goals": [{"id": m.key, "metric": m.key, "target": {"op": ">=", "value": 5}}]}],
    )
    g.save()
    return g


@pytest.mark.parametrize("name", TOOLS)
def test_every_tool_declares_its_success_shape_only(name: str) -> None:
    schema = TOOL_REGISTRY[name].output_schema
    assert schema is not None and schema["type"] == "object" and schema.get("properties"), name
    # A refusal ({"error": "…"}) is sent as text and never meets the schema: it isn't a branch of it.
    assert "anyOf" not in schema, name


def test_goal_list_tracking_reads_and_sets(staff: Any) -> None:
    g = _goal_list(staff)
    read = _call(staff, "goal_list_tracking", {"goal_list": g.slug})
    assert read["goal_list"] == "ops" and isinstance(read["tracked"], list)
    wrote = _call(staff, "goal_list_tracking", {"goal_list": g.slug, "cadences": ["daily", "weekly"]})
    assert sorted(wrote["tracked"]) == ["daily", "weekly"]
    assert "goal_list_tracking" in VALIDATED_TOOLS


def test_goal_list_capture_refuses_a_blank_fill(staff: Any) -> None:
    g = _goal_list(staff)
    out = _call(staff, "goal_list_capture", {"goal_list": g.slug, "cadence": "daily", "fill": ""})
    assert out["error"]["code"] == "invalid_argument" and "1 or more" in out["error"]["message"]


def test_metric_delete_value_says_whether_there_was_one(staff: Any) -> None:
    m = _manual()
    record_entry(m, date(2026, 1, 5), Decimal(3), "", by=staff)
    first = _call(staff, "metric_delete_value", {"key": m.key, "date": "2026-01-05"})
    assert first == {"key": m.key, "date": "2026-01-05", "deleted": True}
    again = _call(staff, "metric_delete_value", {"key": m.key, "date": "2026-01-05"})
    assert again["deleted"] is False
    assert "metric_delete_value" in VALIDATED_TOOLS
