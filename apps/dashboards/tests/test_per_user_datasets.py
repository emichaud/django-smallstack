"""Every shipped dataset whose function takes the request, audited for per-person
rows (X1-3): ``smallstack_approval_requests`` narrows rows between staff members
(an approval kind's view permission), so a shared goal list's history captured
as its maker must not show another staff member the kinds she can't see."""

from __future__ import annotations

import inspect
import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.approvals.models import ApprovalRequest
from apps.approvals.registry import ApprovalKind, register_kind, unregister
from apps.dashboards.models import GoalList, Metric
from apps.dashboards.snapshots import DAILY, capture, current_period
from apps.datasets.registry import all_defs, rows_per_user
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()

#: The decision for each shipped dataset whose function takes the request.
AUDITED = {
    "smallstack_approval_requests": True,  # a kind's view_permission narrows rows between staff
    "smallstack_events": False,  # staff-only dataset; staff see every entry
    "metric_entries": False,  # the entries of metrics you can see: the same for a shared metric's readers
}


def test_every_shipped_dataset_taking_the_request_has_a_decision():
    taking = set()
    for dfn in all_defs():
        try:
            takes = len(inspect.signature(dfn.fn).parameters) >= 1
        except (TypeError, ValueError):
            takes = True
        shipped = dfn.fn.__module__.startswith("apps.") and ".tests" not in dfn.fn.__module__
        if takes and shipped:
            taking.add(dfn.key)
            assert dfn.per_user is not None, f"{dfn.key} takes request: declare per_user"
    assert taking == set(AUDITED)
    assert {k: rows_per_user(d) for d in all_defs() if (k := d.key) in AUDITED} == AUDITED


def test_a_staff_member_doesnt_see_a_captured_count_of_kinds_hidden_from_her(request):
    admin = User.objects.create_user("x13-admin", password="x", is_staff=True, is_superuser=True)
    carol = User.objects.create_user("x13-carol", password="x", is_staff=True)  # no auth.view_user
    register_kind(ApprovalKind(key="x13.payroll", label="Payroll", view_permission="auth.view_user"))
    request.addfinalizer(lambda: unregister("x13.payroll"))
    for i in range(3):
        ApprovalRequest.objects.create(kind="x13.payroll", title=f"raise {i}", requested_by=admin)
    m = Metric.objects.create(
        key="x13-payroll",
        name="Payroll requests",
        dataset="smallstack_approval_requests",
        agg="count",
        filter_tree={"field": "kind", "op": "=", "value": "x13.payroll"},
        created_by=admin,
    )
    goals = GoalList.objects.create(
        name="Payroll",
        slug="x13-goals",
        created_by=admin,
        sections=[{"title": "S", "goals": [{"id": "g1", "metric": m.key, "target": {"op": ">=", "value": 1}}]}],
    )
    capture(goals, current_period(DAILY), by=admin)

    def history(user):
        raw = APIToken.create_token(user=user, name="t", access_level="staff")[1]
        client = Client(headers={"authorization": f"Bearer {raw}"})
        args = {"goal_list": "x13-goals", "cadence": "daily"}
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "goal_list_history", "arguments": args},
        }
        out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["content"][0]["text"]

    assert '"value": 3' in history(admin)
    hers = history(carol)
    assert '"value": 3' not in hers and "Captured as someone else" in hers
