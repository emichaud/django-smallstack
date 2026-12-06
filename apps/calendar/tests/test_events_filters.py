"""The Events dataset's times and place are filterable (Test Lab T3-3, T3-9): the
time comparisons and the text features had no first-party dataset to use them on.
Driven through MCP metric_preview and the REST dataset rows, as the agent did."""

from __future__ import annotations

import json
from datetime import date, time

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.calendar.models import Event
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_events"


@pytest.fixture
def token():
    staff = User.objects.create_user("ev-staff", password="x", is_staff=True)
    _obj, raw = APIToken.create_token(user=staff, name="ev", access_level="staff")
    return raw


@pytest.fixture
def events():
    day = date(2026, 12, 1)
    Event.objects.create(
        title="Late", start_date=day, all_day=False, start_time=time(19), end_time=time(21), location="Hall"
    )
    Event.objects.create(title="Later", start_date=day, all_day=False, start_time=time(20), location="")
    Event.objects.create(title="Morning", start_date=day, all_day=False, start_time=time(9), location="Room 2")
    Event.objects.create(title="All day", start_date=day)


def _preview(token, tree):
    client = Client(headers={"authorization": f"Bearer {token}"})
    args = {"dataset": DS, "agg": "count", "filter_tree": tree}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "metric_preview", "arguments": args}}
    out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
    return json.loads(out["result"]["content"][0]["text"])


@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        ({"field": "start_time", "op": ">", "value": "18:00"}, 2),
        ({"field": "start_time", "op": "between", "value": "08:00", "value2": "19:00"}, 2),
        ({"field": "end_time", "op": "isnull", "value": True}, 3),
        ({"field": "location", "op": "contains", "value": "room"}, 1),
        ({"field": "location", "op": "isnull", "value": True}, 2),  # blank text counts as empty
    ],
)
def test_mcp_filters_on_times_and_place(token, events, tree, expected):
    out = _preview(token, tree)
    assert out.get("problems") in (None, []) and out["result"]["value"] == expected, out


def test_rest_rows_filter_on_a_time(token, events):
    client = Client(headers={"authorization": f"Bearer {token}"})
    resp = client.get(f"/smallstack/datasets/{DS}/", {"start_time__gt": "18:00", "format": "json"})
    assert resp.status_code == 200
    body = resp.json()
    assert body.get("total", body.get("count")) == 2, body
