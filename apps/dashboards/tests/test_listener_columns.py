"""A listener over data without the column it is sent (evaluation 55 T2-10).

A pie over users sends ``is_staff``; a card over requests listening to it with
no ``listen.map`` was saved with no word over REST and MCP, and only failed on
the click ("Can't show this card: ... unknown field 'is_staff'"). Like a
one-ended channel, it is saved as is but said: in the add / update reply, the
board's values, and on the arranging page."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()

SENDER = {
    "id": "u1",
    "type": "pie",
    "dataset": "smallstack_users",
    "agg": "count",
    "title": "Users staff",
    "options": {"dimension": "is_staff", "publish": "is_staff"},
}
LISTENER = {
    "id": "l2",
    "type": "metric",
    "dataset": "smallstack_requests",
    "agg": "count",
    "title": "Reqs listening users",
    "options": {"listen": {"channel": "is_staff"}},
}
SAID = "Reqs listening users listens to 'is_staff', but its data has no column 'is_staff' to narrow by"


@pytest.fixture
def admin():
    return User.objects.create_superuser("t210-admin", "t210@example.com", "pw")


@pytest.fixture
def rest(admin):
    return Client(headers={"authorization": f"Bearer {APIToken.create_token(user=admin, name='t210')[1]}"})


@pytest.fixture
def board(rest):
    resp = rest.post(
        "/smallstack/api/dashboards/boards/",
        json.dumps({"name": "T210 links", "visibility": "personal"}),
        content_type="application/json",
    )
    assert resp.status_code == 201, resp.content
    return resp.json()["slug"]


def _add(rest, slug, cell):
    resp = rest.post(f"/smallstack/dashboards/api/boards/{slug}/cells/", json.dumps(cell), "application/json")
    assert resp.status_code == 201, resp.json()
    return resp.json()


def _mcp(rest, tool, **arguments):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
    return json.loads(out["result"]["content"][0]["text"])


def test_rest_add_says_the_listeners_data_lacks_the_sent_column(rest, board):
    _add(rest, board, SENDER)
    reply = _add(rest, board, LISTENER)
    assert any(w.startswith(SAID) and "Users staff" in w and "listen.map" in w for w in reply["warnings"])
    # Saved as is, and the board's values say it too.
    assert Dashboard.objects.get(slug=board).cell("l2")["options"]["listen"] == {"channel": "is_staff"}
    values = rest.get(f"/smallstack/dashboards/api/boards/{board}/values/").json()
    assert any(w.startswith(SAID) for w in values["warnings"])
    # Matched to a column it can filter, the warning goes.
    resp = rest.patch(
        f"/smallstack/dashboards/api/boards/{board}/cells/l2/",
        json.dumps({"options": {"listen": {"channel": "is_staff", "map": {"is_staff": "method"}}}}),
        "application/json",
    )
    assert resp.status_code == 200, resp.json()
    assert not any("narrow by" in w for w in resp.json().get("warnings", []))


def test_mcp_add_says_it_too(rest, board):
    assert "error" not in _mcp(rest, "dashboard_add_card", dashboard=board, **SENDER)
    out = _mcp(rest, "dashboard_add_card", dashboard=board, **LISTENER)
    assert any(w.startswith(SAID) for w in out["warnings"]), out


def test_a_listener_over_the_senders_own_column_or_a_day_isnt_warned(rest, board):
    _add(rest, board, {**SENDER, "dataset": "smallstack_requests", "options": {"dimension": "method", "publish": "m"}})
    reply = _add(rest, board, {**LISTENER, "options": {"listen": {"channel": "m"}}})
    assert not any("narrow by" in w for w in reply.get("warnings", []))
    # A calendar's day lands on the listener's period column.
    calendar = {"calendars": "smallstack_events", "publish": "day"}
    _add(rest, board, {"id": "cal", "type": "calendar", "options": calendar})
    day = {**LISTENER, "id": "l3", "period_field": "timestamp", "options": {"listen": {"channel": "day"}}}
    reply = _add(rest, board, day)
    assert not any("narrow by" in w for w in reply.get("warnings", [])), reply
    # Without a period column, a day has nowhere to land: said.
    reply = _add(rest, board, {**day, "id": "l4", "period_field": "", "title": "No period"})
    assert any(w.startswith("No period listens to 'day', but its data has no column 'date'") for w in reply["warnings"])


def test_the_arranging_page_says_it(rest, admin, board):
    _add(rest, board, SENDER)
    _add(rest, board, LISTENER)
    page = Client()
    page.force_login(admin)
    html = page.get(Dashboard.objects.get(slug=board).get_absolute_url()).content.decode()
    assert "Reqs listening users listens to “is_staff”, but its data has no column “is_staff”" in html
