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
