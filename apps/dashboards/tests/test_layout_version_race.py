"""Two writers holding the same layout version can't both get through (X1-1).

``DashboardForm.clean`` checked ``version`` and the save came later, outside any
lock: two concurrent writes that read one version both passed the check and the
second undid the first. The compare-and-set now runs again inside the save's own
transaction (``Dashboard.save`` with ``expected_version``). The interleave is
made deterministic here: a second writer commits between the first writer's
check and its save, exactly the window two threads hit. (A thread-level run
against a live server is in the round's notes.)"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards import forms as dashboard_forms
from apps.dashboards.boards import layout_version
from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


def _note(cid, x, text):
    return {"id": cid, "type": "text", "options": {"markdown": text}, "x": x, "y": 0, "w": 3, "h": 2}


@pytest.fixture
def board():
    d = Dashboard(name="Race", slug="x1-race", layout=[_note("c1", 0, "one"), _note("c2", 3, "two")])
    d.save()
    return d


@pytest.fixture
def agent():
    staff = User.objects.create_user("x1-staff", password="x", is_staff=True)
    raw = APIToken.create_token(user=staff, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})

    def call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return rest, call


@pytest.fixture
def other_writer_between_check_and_save(monkeypatch):
    """After the form's own version check, before its save: another writer's
    change (c2 retitled) lands, as a second thread's committed write would."""
    original = dashboard_forms.DashboardForm.clean

    def clean(self):
        cleaned = original(self)
        stored = Dashboard.objects.get(slug="x1-race")
        stored.layout = [{**c, "title": "OTHER WRITER"} if c["id"] == "c2" else c for c in stored.layout]
        stored.save()
        return cleaned

    monkeypatch.setattr(dashboard_forms.DashboardForm, "clean", clean)


def _cells():
    return {c["id"]: c for c in Dashboard.objects.get(slug="x1-race").layout}


def test_rest_patch_with_the_same_version_as_a_write_that_landed_first_is_a_409(
    board, agent, other_writer_between_check_and_save
):
    rest, _call = agent
    read = rest.get(f"/smallstack/api/dashboards/boards/{board.pk}/").json()
    layout = [{**c, "title": "MINE"} if c["id"] == "c1" else c for c in read["layout"]]
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"layout": layout, "version": read["version"]}),
        "application/json",
    )
    assert resp.status_code == 409, resp.json()
    assert "changed since you read it" in json.dumps(resp.json())
    cells = _cells()
    assert cells["c2"]["title"] == "OTHER WRITER" and "title" not in cells["c1"]  # theirs kept, mine not written


def test_mcp_update_dashboard_likewise_says_conflict(board, agent, other_writer_between_check_and_save):
    _rest, call = agent
    _e, read = call("get_dashboard", slug="x1-race")
    layout = [{**c, "title": "MINE"} if c["id"] == "c1" else c for c in read["layout"]]
    is_error, out = call("update_dashboard", slug="x1-race", layout=layout, version=read["version"])
    assert is_error is True and out["error"]["code"] == "conflict", out
    assert _cells()["c2"]["title"] == "OTHER WRITER" and "title" not in _cells()["c1"]


def test_a_write_without_version_still_replaces_the_layout(board, agent):
    rest, _call = agent
    read = rest.get(f"/smallstack/api/dashboards/boards/{board.pk}/").json()
    layout = [{**c, "title": "MINE"} if c["id"] == "c1" else c for c in read["layout"]]
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/", json.dumps({"layout": layout}), "application/json"
    )
    assert resp.status_code == 200 and _cells()["c1"]["title"] == "MINE"
    assert resp.json()["version"] == layout_version(Dashboard.objects.get(slug="x1-race").layout)


def test_agents_are_told_to_send_version_where_they_look(agent, client):
    # X1-2: the MCP tool list and the OpenAPI for PATCH/PUT boards/<id>/.
    rest, _call = agent
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    tools = {t["name"]: t for t in rest.post("/mcp", json.dumps(body), "application/json").json()["result"]["tools"]}
    update = tools["update_dashboard"]
    assert "version" in update["description"] and "conflict" in update["description"]
    assert "get_dashboard" in update["inputSchema"]["properties"]["version"].get("description", "")
    spec = client.get("/api/schema/openapi.json").json()
    board = next(v for k, v in spec["paths"].items() if k.endswith("/dashboards/boards/{id}/"))
    assert "409" in board["patch"]["responses"] and "409" in board["put"]["responses"]
    assert "409" in spec["components"]["schemas"]["Dashboard"]["properties"]["version"]["description"]
