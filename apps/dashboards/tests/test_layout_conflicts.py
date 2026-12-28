"""A page left open can't undo what an agent changed meanwhile (V3-1).

The page saved its whole layout as it loaded it: an agent's card edit was put
back and a card the agent added was deleted, silently. The page's save now
carries the layout's version and a stale one is a 409 the page explains; the
card menu's Remove takes away one card on the server. Plus the REST add and
remove routes and the card bodies in OpenAPI (V3-5)."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.boards import layout_version
from apps.dashboards.models import Dashboard
from apps.dashboards.views import DashboardPageView
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


def _note(cid, x, y=0, text="hi"):
    return {"id": cid, "type": "text", "options": {"markdown": text}, "x": x, "y": y, "w": 3, "h": 2}


@pytest.fixture
def staff():
    return User.objects.create_user("race-staff", password="x", is_staff=True)


@pytest.fixture
def page(staff):
    client = Client()
    client.force_login(staff)
    return client


@pytest.fixture
def call(staff):
    raw = APIToken.create_token(user=staff, name="race", access_level="staff")[1]
    client = Client(headers={"authorization": f"Bearer {raw}"})

    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return _call


@pytest.fixture
def board(staff):
    d = Dashboard(name="Race", slug="race", layout=[_note("c1", 0), _note("c2", 3), _note("c3", 6), _note("c4", 9)])
    d.save()
    return d


def _loaded(staff, slug="race"):
    """What the page holds when it opens: the layout and its version."""
    editor = DashboardPageView.editor(Dashboard.objects.get(slug=slug), staff)
    return [dict(c) for c in editor["layout"]], editor["version"]


def _ids():
    return {c["id"]: c for c in Dashboard.objects.get(slug="race").layout}


def test_the_editor_carries_the_layout_version(page, board):
    html = page.get("/smallstack/dashboards/d/race/").content.decode()
    assert layout_version(Dashboard.objects.get(slug="race").layout) in html


def test_a_stale_page_save_is_a_409_and_the_agents_changes_stay(page, call, staff, board):
    layout, version = _loaded(staff)
    assert call("dashboard_update_card", dashboard="race", cell_id="c4", title="AGENT", y=4)[0] is False
    assert (
        call("dashboard_add_card", dashboard="race", type="text", id="agentnote", options={"markdown": "a"})[0] is False
    )
    stale = [c for c in layout if c["id"] != "c3"]
    resp = page.post(
        "/smallstack/dashboards/d/race/layout/", json.dumps({"layout": stale, "version": version}), "application/json"
    )
    assert resp.status_code == 409 and resp.json()["conflict"] is True
    assert "Reload" in resp.json()["errors"][0]
    cells = _ids()
    assert cells["c4"]["title"] == "AGENT" and "agentnote" in cells and "c3" in cells


def test_a_current_page_save_goes_through(page, staff, board):
    layout, version = _loaded(staff)
    moved = [{**c, "y": 2} if c["id"] == "c1" else c for c in layout]
    resp = page.post(
        "/smallstack/dashboards/d/race/layout/", json.dumps({"layout": moved, "version": version}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    assert _ids()["c1"]["y"] == 2 and resp.json()["version"] == layout_version(
        Dashboard.objects.get(slug="race").layout
    )


def test_the_card_menus_remove_takes_one_card_and_keeps_the_agents(page, call, staff, board):
    _loaded(staff)
    call("dashboard_update_card", dashboard="race", cell_id="c4", title="AGENT", y=4)
    call("dashboard_add_card", dashboard="race", type="text", id="agentnote", options={"markdown": "a"})
    resp = page.post("/smallstack/dashboards/d/race/cells/c3/remove/")
    assert resp.status_code == 200, resp.json()
    cells = _ids()
    assert "c3" not in cells and cells["c4"]["title"] == "AGENT" and "agentnote" in cells


def test_remove_needs_edit_rights_and_csrf(board, staff):
    viewer = User.objects.create_user("race-viewer", password="x")
    Dashboard.objects.filter(slug="race").update(shared_with_everyone=True)
    client = Client()
    client.force_login(viewer)
    assert client.post("/smallstack/dashboards/d/race/cells/c3/remove/").status_code in (403, 404)
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(staff)
    assert strict.post("/smallstack/dashboards/d/race/cells/c3/remove/").status_code == 403
    assert "c3" in _ids()


def test_rest_adds_and_removes_one_card(staff, board):
    raw = APIToken.create_token(user=staff, name="r", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    url = "/smallstack/dashboards/api/boards/race/cells/"
    resp = rest.post(url, json.dumps({"type": "text", "id": "added", "options": {"markdown": "x"}}), "application/json")
    assert resp.status_code == 201, resp.json()
    assert "added" in _ids() and resp.json()["cell"]["y"] == 2
    bad = rest.post(url, json.dumps({"type": "text", "colour": "red"}), "application/json")
    assert bad.status_code == 400 and "colour" in bad.json()["error"]["message"]
    assert rest.delete(url + "added/").status_code == 200 and "added" not in _ids()
    assert rest.delete(url + "added/").status_code == 404
    ro = Client(
        headers={"authorization": f"Bearer {APIToken.create_token(user=staff, name='ro', access_level='readonly')[1]}"}
    )
    assert ro.delete(url + "c1/").status_code == 403 and "c1" in _ids()


def test_openapi_describes_the_card_bodies(client):
    paths = client.get("/api/schema/openapi.json").json()["paths"]
    one = next(v for k, v in paths.items() if k.endswith("/boards/{slug}/cells/{cell_id}/"))
    patch = one["patch"]["requestBody"]["content"]["application/json"]["schema"]
    assert {"x", "y", "title", "options", "filter_tree"} <= set(patch["properties"]) and "component" not in patch[
        "properties"
    ]
    assert "delete" in one
    many = next(v for k, v in paths.items() if k.endswith("/boards/{slug}/cells/"))
    assert "component" in many["post"]["requestBody"]["content"]["application/json"]["schema"]["properties"]
