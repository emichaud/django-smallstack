"""``@calendar_dataset(access=…)`` opens the dataset as well as the calendar
(Test Lab carryover C3-1): one declaration made a calendar everyone signed in
could see over a dataset only staff could build a metric on."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

from apps.calendar import calendar_dataset
from apps.calendar.registry import get_spec, unregister
from apps.datasets.registry import get_def
from apps.datasets.registry import unregister as unregister_dataset
from apps.heartbeat.models import MaintenanceWindow
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


def _preview_as(user, dataset_key):
    _obj, raw = APIToken.create_token(user=user, name="t", access_level="staff")
    client = Client(headers={"authorization": f"Bearer {raw}"})
    args = {"dataset": dataset_key, "agg": "count"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "metric_preview", "arguments": args}}
    out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
    return json.loads(out["result"]["content"][0]["text"])


@pytest.mark.parametrize("access", ["authenticated", "auth"])
def test_one_access_opens_the_calendar_and_its_dataset(access):
    key = "t_cal_both"
    now = timezone.now()
    MaintenanceWindow.objects.create(title="Patch", start=now, end=now + timedelta(hours=1))
    member = User.objects.create_user("cal-member", password="x")
    try:

        @calendar_dataset(key, start="start", end="end", title="title", access=access, label="Windows")
        def windows():
            return MaintenanceWindow.objects.all()

        assert get_spec(key).access == "authenticated"
        assert get_def(key).access == "auth"
        out = _preview_as(member, key)
        assert out.get("problems") in (None, []) and out["result"]["value"] == 1, out
    finally:
        unregister(key)
        unregister_dataset(key)


def test_dataset_access_sets_the_dataset_apart():
    key = "t_cal_apart"
    member = User.objects.create_user("cal-member2", password="x")
    try:

        @calendar_dataset(key, start="start", access="authenticated", dataset_access="staff")
        def windows():
            return MaintenanceWindow.objects.all()

        assert get_spec(key).access == "authenticated" and get_def(key).access == "staff"
        refused = _preview_as(member, key)
        assert refused.get("ok") is False and refused["problems"], refused
    finally:
        unregister(key)
        unregister_dataset(key)


def test_the_default_is_staff_for_both():
    key = "t_cal_default"
    try:

        @calendar_dataset(key, start="start")
        def windows():
            return MaintenanceWindow.objects.all()

        assert get_spec(key).access == "staff" and get_def(key).access == "staff"
    finally:
        unregister(key)
        unregister_dataset(key)


def _mcp(user, tool, **arguments):
    _obj, raw = APIToken.create_token(user=user, name="t", access_level="staff")
    client = Client(headers={"authorization": f"Bearer {raw}"})
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
    return json.loads(out["result"]["content"][0]["text"])


def test_a_row_scoped_calendar_dataset_stays_staff_so_a_shared_capture_cant_show_a_member_others_rows():
    # V3-2: a shared goal list's history is captured as its (staff) maker. Over a
    # dataset whose rows are per person, opening the dataset to members showed a
    # member the maker's count, private rows of others included.
    from apps.calendar.datasets import visible_events
    from apps.calendar.models import Event
    from apps.dashboards.models import GoalList, Metric
    from apps.dashboards.snapshots import DAILY, capture, current_period

    key = "t_cal_scoped"
    admin = User.objects.create_user("cal-admin", password="x", is_staff=True, is_superuser=True)
    member = User.objects.create_user("cal-alice", password="x")
    today = timezone.localdate()
    Event.objects.create(title="Mine", start_date=today, created_by=member)
    Event.objects.create(title="Hers, private", start_date=today, created_by=admin, visibility="private")
    Event.objects.create(title="Also private", start_date=today, created_by=admin, visibility="private")
    try:

        @calendar_dataset(key, start="start_date", title="title", access="authenticated", label="Scoped")
        def scoped(request=None):
            return visible_events(getattr(request, "user", None))

        Metric.objects.create(key="t_scoped_count", name="Scoped", dataset=key, agg="count", created_by=admin)
        goals = GoalList.objects.create(
            name="Scoped goals",
            slug="scoped-goals",
            created_by=admin,
            sections=[
                {"title": "S", "goals": [{"id": "g1", "metric": "t_scoped_count", "target": {"op": ">=", "value": 1}}]}
            ],
        )
        capture(goals, current_period(DAILY), by=admin)
        history = json.dumps(_mcp(member, "goal_list_history", goal_list="scoped-goals", cadence="daily"))
        assert '"value": 3' not in history and "access" in history  # restricted, not admin's 3
        assert '"value": 3' in json.dumps(_mcp(admin, "goal_list_history", goal_list="scoped-goals", cadence="daily"))
        assert get_spec(key).access == "authenticated" and get_def(key).access == "staff"
    finally:
        unregister(key)
        unregister_dataset(key)


def test_a_row_scoped_calendar_dataset_opens_only_when_asked():
    key = "t_cal_scoped_asked"
    try:

        @calendar_dataset(key, start="start", access="authenticated", dataset_access="auth")
        def windows(request=None):
            return MaintenanceWindow.objects.all()

        assert get_def(key).access == "auth"
    finally:
        unregister(key)
        unregister_dataset(key)
