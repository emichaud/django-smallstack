"""A dashboard stored before a filter rule tightened is not frozen (V1-4).

Upgrading to stricter filter values left boards holding cards whose stored filter
the new rules refuse. Every write validated the whole layout, so with two such
cards nothing could be saved: fixing one was refused for the other, a healthy
card couldn't be retitled, the board couldn't be renamed. Now a write is refused
only for what it changes; a card left exactly as stored keeps its problem, which
the snapshot names on the card. The bad cells are written straight to the
database, as an upgrade leaves them."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Component, Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
EV = {"dataset": "smallstack_events", "agg": "count", "measure": "", "period_field": "start_date"}
REVERSED = {"field": "start_date", "op": "between", "value": "2026-01-31", "value2": "2026-01-01"}
BAD_TIME = {"field": "start_time", "op": "=", "value": "25:00"}
GOOD = {"field": "start_date", "op": "between", "value": "2026-01-01", "value2": "2026-01-31"}


@pytest.fixture
def staff():
    return User.objects.create_user("stale-staff", password="x", is_staff=True)


@pytest.fixture
def token(staff):
    return APIToken.create_token(user=staff, name="stale", access_level="staff")[1]


@pytest.fixture
def rest(token):
    return Client(headers={"authorization": f"Bearer {token}"})


@pytest.fixture
def call(token):
    client = Client(headers={"authorization": f"Bearer {token}"})

    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return _call


@pytest.fixture
def board():
    d = Dashboard(name="Upgraded", slug="upgraded", layout=[])
    d.save()
    layout = [
        {"id": "rev", "type": "metric", **EV, "filter_tree": REVERSED, "options": {}, "x": 0, "y": 0, "w": 3, "h": 2},
        {"id": "tod", "type": "metric", **EV, "filter_tree": BAD_TIME, "options": {}, "x": 3, "y": 0, "w": 3, "h": 2},
        {"id": "ok", "type": "text", "options": {"markdown": "hi"}, "x": 6, "y": 0, "w": 3, "h": 2},
    ]
    Dashboard.objects.filter(pk=d.pk).update(layout=layout)  # as 0.34.1 saved it, before the rules tightened
    return d


def _cells():
    return {c["id"]: c for c in Dashboard.objects.get(slug="upgraded").layout}


def test_a_healthy_card_can_be_edited_beside_two_broken_ones(rest, board):
    resp = rest.patch(
        "/smallstack/dashboards/api/boards/upgraded/cells/ok/", json.dumps({"title": "hello"}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    cells = _cells()
    assert cells["ok"]["title"] == "hello"
    assert cells["rev"]["filter_tree"] == REVERSED and cells["tod"]["filter_tree"] == BAD_TIME  # kept as stored


def test_each_broken_card_is_fixed_on_its_own(rest, call, board):
    resp = rest.patch(
        "/smallstack/dashboards/api/boards/upgraded/cells/rev/", json.dumps({"filter_tree": GOOD}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    assert _cells()["rev"]["filter_tree"] == GOOD and _cells()["tod"]["filter_tree"] == BAD_TIME
    is_error, out = call(
        "dashboard_update_card", dashboard="upgraded", cell_id="tod", filter_tree={**BAD_TIME, "value": "18:00"}
    )
    assert is_error is False, out
    assert _cells()["tod"]["filter_tree"]["value"] == "18:00"


def test_a_broken_card_changed_to_another_bad_filter_is_still_refused(call, board):
    is_error, out = call(
        "dashboard_update_card", dashboard="upgraded", cell_id="rev", filter_tree={**BAD_TIME, "value": "26:00"}
    )
    assert is_error is True and any("26:00" in p for p in out["error"]["fields"]), out
    assert _cells()["rev"]["filter_tree"] == REVERSED


def test_the_board_can_be_renamed_and_the_snapshot_names_each_problem(call, board):
    is_error, out = call("update_dashboard", slug="upgraded", name="Renamed")
    assert is_error is False, out
    assert Dashboard.objects.get(slug="upgraded").name == "Renamed"
    cells = {c["id"]: c for c in call("dashboard_snapshot", dashboard="upgraded")[1]["cells"]}
    assert any("swap them" in p for p in cells["rev"]["problems"])
    assert any("25:00" in p for p in cells["tod"]["problems"])
    assert "problems" not in cells["ok"]


def test_a_new_card_with_a_bad_filter_is_refused(call, board):
    is_error, out = call(
        "dashboard_add_card", dashboard="upgraded", type="metric", **EV, filter_tree=REVERSED, x=0, y=4
    )
    assert is_error is True and out["error"]["code"] == "validation_error" and out["error"]["fields"], out


def test_the_page_save_keeps_broken_cards_and_moves_the_rest(staff, board):
    client = Client()
    client.force_login(staff)
    layout = Dashboard.objects.get(slug="upgraded").layout
    moved = [{**c, "y": 3} if c["id"] == "ok" else c for c in layout]
    resp = client.post("/smallstack/dashboards/d/upgraded/layout/", json.dumps({"layout": moved}), "application/json")
    assert resp.status_code == 200, resp.json()
    assert _cells()["ok"]["y"] == 3 and _cells()["rev"]["filter_tree"] == REVERSED


def test_a_saved_card_with_a_stale_filter_can_be_renamed(call):
    comp = Component(key="stale-card", name="Stale", type="metric", **EV, filter_tree={})
    comp.save()
    Component.objects.filter(pk=comp.pk).update(filter_tree=REVERSED)
    is_error, out = call("update_component", key="stale-card", name="Renamed card")
    assert is_error is False, out
    assert Component.objects.get(pk=comp.pk).name == "Renamed card"
    is_error, out = call("update_component", key="stale-card", filter_tree=BAD_TIME)
    assert is_error is True  # a change to its design is still checked


def test_the_page_save_keeps_a_broken_card_the_grid_moved(staff, board):
    # W1-2 / W3-4: Arrange closes gaps, so a broken card's y changes on Save.
    client = Client()
    client.force_login(staff)
    layout = Dashboard.objects.get(slug="upgraded").layout
    shifted = [{**c, "y": c["y"] + 2} for c in layout]
    resp = client.post("/smallstack/dashboards/d/upgraded/layout/", json.dumps({"layout": shifted}), "application/json")
    assert resp.status_code == 200, resp.json()
    cells = _cells()
    assert cells["rev"]["y"] == 2 and cells["rev"]["filter_tree"] == REVERSED and cells["tod"]["y"] == 2


def test_a_broken_card_can_be_moved_on_its_own(call, board):
    is_error, out = call("dashboard_update_card", dashboard="upgraded", cell_id="tod", x=0, y=4, w=4)
    assert is_error is False, out
    cell = _cells()["tod"]
    assert (cell["x"], cell["y"], cell["w"]) == (0, 4, 4) and cell["filter_tree"] == BAD_TIME
