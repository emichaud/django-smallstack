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
from apps.smallstack.template_hygiene import FRAMEWORK_APPS

pytestmark = pytest.mark.django_db

User = get_user_model()

#: The decision for each shipped dataset whose function takes the request.
AUDITED = {
    "smallstack_approval_requests": True,  # a kind's view_permission narrows rows between staff
    "smallstack_events": False,  # staff-only dataset; staff see every entry
    "metric_entries": False,  # the entries of metrics you can see: the same for a shared metric's readers
    "smallstack_log_records": True,  # the access events need accounts.view_user (G5-2/c1149)
}


def test_every_shipped_dataset_taking_the_request_has_a_decision():
    taking = set()
    for dfn in all_defs():
        try:
            takes = len(inspect.signature(dfn.fn).parameters) >= 1
        except (TypeError, ValueError):
            takes = True
        # SmallStack's own apps only: a project's datasets live under apps.* too.
        module = dfn.fn.__module__.split(".")
        shipped = module[0] == "apps" and len(module) > 1 and module[1] in FRAMEWORK_APPS and "tests" not in module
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


def _history(user, slug):
    raw = APIToken.create_token(user=user, name="t", access_level="staff")[1]
    client = Client(headers={"authorization": f"Bearer {raw}"})
    args = {"goal_list": slug, "cadence": "daily"}
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "goal_list_history", "arguments": args},
    }
    out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
    return out["result"]["content"][0]["text"]


def test_captured_hand_entered_values_follow_the_metrics_own_sharing():
    # Y1-3: bob's personal hand-entered metric, summed by admin's shared metric over
    # the entries dataset, showed alice bob's private values in shared history.
    from datetime import date, timedelta

    from apps.dashboards.models import MetricEntry

    admin = User.objects.create_user("y13-admin", password="x", is_staff=True, is_superuser=True)
    bob = User.objects.create_user("y13-bob", password="x")
    alice = User.objects.create_user("y13-alice", password="x")
    private = Metric(key="y13-bob-spend", name="Bob's spend", source="manual", agg="sum", owner=bob, created_by=bob)
    private.save()
    for n, value in enumerate((1000, 2000, 1000, 6)):
        MetricEntry.objects.create(metric=private, date=date.today() - timedelta(days=n), value=value)
    shared_manual = Metric(key="y13-csat", name="CSAT", source="manual", agg="latest", created_by=admin)
    shared_manual.save()
    MetricEntry.objects.create(metric=shared_manual, date=date.today(), value=91)
    total = Metric.objects.create(
        key="y13-total", name="All entries", dataset="metric_entries", agg="sum", measure="value", created_by=admin
    )
    goals = GoalList.objects.create(
        name="Y13",
        slug="y13-goals",
        created_by=admin,
        sections=[
            {
                "title": "S",
                "goals": [
                    {"id": "g1", "metric": total.key, "target": {"op": ">=", "value": 1}},
                    {"id": "g2", "metric": shared_manual.key, "target": {"op": ">=", "value": 90}},
                ],
            }
        ],
    )
    capture(goals, current_period(DAILY), by=admin)
    assert "4097" in _history(admin, "y13-goals")  # the maker's own capture: 4006 + 91
    hers = _history(alice, "y13-goals")
    assert "4097" not in hers and "4006" not in hers
    assert '"value": 91' in hers  # a shared hand-entered metric's history is still hers to read
    # Z1-8: she can open "All entries", so she isn't told she can't; it's captured as someone else.
    assert "Captured as someone else" in hers and "a metric you can't open" not in hers


def test_the_history_page_keeps_a_private_hand_entered_value_from_a_shared_lists_readers():
    """Evaluation 55 round 2 (Y1-3, Z1-8), on the page the original repro read:
    the goal list's history grid and one capture's detail. Alice and bob may
    open "All entries" (admin's shared sum over the entries dataset), captured
    as admin over bob's private metric too: neither sees that capture's number,
    neither is told they can't open the metric, and the shared CSAT stays."""
    import html as html_lib
    from datetime import date, timedelta

    from apps.dashboards.models import MetricEntry

    admin = User.objects.create_user("y13p-admin", password="x", is_staff=True, is_superuser=True)
    bob = User.objects.create_user("y13p-bob", password="x")
    alice = User.objects.create_user("y13p-alice", password="x")
    private = Metric(key="y13p-bob", name="Bob's spend", source="manual", agg="sum", owner=bob, created_by=bob)
    private.save()
    for n, value in enumerate((1000, 2000, 1000, 6)):
        MetricEntry.objects.create(metric=private, date=date.today() - timedelta(days=n), value=value)
    csat = Metric(key="y13p-csat", name="CSAT", source="manual", agg="latest", created_by=admin)
    csat.save()
    MetricEntry.objects.create(metric=csat, date=date.today(), value=91)
    total = Metric.objects.create(
        key="y13p-total", name="All entries", dataset="metric_entries", agg="sum", measure="value", created_by=admin
    )
    GoalList.objects.create(
        name="Y13 page",
        slug="y13p-goals",
        created_by=admin,
        sections=[
            {
                "title": "S",
                "goals": [
                    {"id": "g1", "metric": total.key, "target": {"op": ">=", "value": 1}},
                    {"id": "g2", "metric": csat.key, "target": {"op": ">=", "value": 90}},
                ],
            }
        ],
    )
    period = current_period(DAILY)
    capture(GoalList.objects.get(slug="y13p-goals"), period, by=admin)

    def page(user, extra=""):
        client = Client()
        client.force_login(user)
        resp = client.get(f"/smallstack/dashboards/g/y13p-goals/history/?cadence=daily{extra}")
        assert resp.status_code == 200
        return html_lib.unescape(resp.content.decode())

    assert "4,097" in page(admin)  # the maker's own capture: 4,006 + 91
    for reader in (alice, bob):
        for shown in (page(reader), page(reader, f"&at={period.key}")):
            assert "4,097" not in shown and "4,006" not in shown, reader
            assert "91" in shown
            assert "Captured as someone else" in shown and "a metric you can't open" not in shown
