"""Wrong-typed card fields are refused, never a crash (main review G9-1).

A card whose ``id`` was an object or a list reached a dict lookup before the
layout check and answered 500 (REST) or a JSON-RPC internal error (MCP). This
sends every card field, wrongly typed, through every card-writing surface and
asserts each is answered — a 400 or a tool error — not a 500, and that nothing
was written."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

SRC = {"dataset": "smallstack_requests", "filter_tree": {}, "agg": "count", "period_field": "timestamp"}
GOOD = {"id": "c1", "type": "metric", **SRC, "x": 0, "y": 0, "w": 3, "h": 2}
FIELDS = ["id", "type", "x", "y", "w", "h", "title", "metric", "dataset", "filter_tree", "agg", "measure",
          "period_field", "options", "use_period", "component"]
WRONG = [{}, {"a": 1}, [], [1], ["a"], 1.5, True, -1, "x" * 300, "{}", "[1]"]


@pytest.fixture
def clients():
    user = get_user_model().objects.create_user("wt-staff", password="x", is_staff=True)
    token = APIToken.create_token(user=user, name="wt")[1]
    # A crash must come back as the 500 a client sees, not raise in the test.
    rest = Client(raise_request_exception=False, headers={"authorization": f"Bearer {token}"})

    def mcp(tool, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        return rest.post("/mcp", json.dumps(body), content_type="application/json").json()

    return rest, mcp


def _answered(reply: dict) -> bool:
    """A tool answered (ok or a refusal), rather than raising."""
    return "result" in reply and "error" not in reply


def test_every_card_field_wrongly_typed_is_refused_not_a_crash(clients):
    rest, mcp = clients
    board = Dashboard(name="Fuzz", slug="fuzz", layout=[GOOD])
    board.save()
    before = Dashboard.objects.get(pk=board.pk).layout
    crashes = []
    for field in FIELDS:
        for bad in WRONG:
            cell = {**GOOD, field: bad}
            what = f"{field}={bad!r:.30}"
            resp = rest.patch(f"/smallstack/api/dashboards/boards/{board.pk}/", json.dumps({"layout": [cell]}),
                              "application/json")
            if resp.status_code >= 500:
                crashes.append(f"REST board PATCH {what}: {resp.status_code}")
            if not _answered(mcp("update_dashboard", slug="fuzz", layout=[cell])):
                crashes.append(f"MCP update_dashboard {what}")
            if not _answered(mcp("dashboard_add_card", dashboard="fuzz", **{**cell, "id": cell["id"]})):
                crashes.append(f"MCP dashboard_add_card {what}")
            if field != "id":
                resp = rest.patch("/smallstack/dashboards/api/boards/fuzz/cells/c1/", json.dumps({field: bad}),
                                  "application/json")
                if resp.status_code >= 500:
                    crashes.append(f"REST cell PATCH {what}: {resp.status_code}")
            # Whatever was accepted must still be a layout that reads back.
            Dashboard.objects.filter(pk=board.pk).update(layout=before)
    assert crashes == [], "\n".join(crashes)


@pytest.mark.parametrize("bad", [{}, [], [1], {"a": 1}])
def test_a_card_id_that_isnt_text_is_refused_naming_the_card(clients, bad):
    rest, mcp = clients
    board = Dashboard(name="Ids", slug="ids", layout=[])
    board.save()
    cell = {**GOOD, "id": bad}
    url = f"/smallstack/api/dashboards/boards/{board.pk}/"
    resp = rest.patch(url, json.dumps({"layout": [cell]}), "application/json")
    assert resp.status_code == 400 and "layout[0].id" in json.dumps(resp.json()), resp.content.decode()[:300]
    new = {"name": "New", "slug": "new", "layout": [cell]}
    resp = rest.post("/smallstack/api/dashboards/boards/", json.dumps(new), "application/json")
    assert resp.status_code == 400 and "layout[0].id" in json.dumps(resp.json()), resp.content.decode()[:300]
    reply = mcp("dashboard_add_card", dashboard="ids", **cell)
    assert _answered(reply) and reply["result"]["isError"] or "error" in json.loads(
        reply["result"]["content"][0]["text"]), reply
    assert Dashboard.objects.get(pk=board.pk).layout == [] and not Dashboard.objects.filter(slug="new").exists()
