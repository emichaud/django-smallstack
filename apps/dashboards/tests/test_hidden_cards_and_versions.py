"""Second gate (W3): a redacted read can't destroy data on write, whole-layout
writes and the Edit card dialog refuse a stale write, and a per-person count
captured as its maker isn't shown to others.

- W3-1: an editor who can't read one card's data got the card without its
  filter (V3-3), wrote the layout back and erased the filter. Such a card now goes
  back as stored; changing it is refused.
- W3-6: that editor no longer sees its filter anywhere: page editor JSON, the
  Edit card dialog (refused), write responses.
- W3-2 / W3-3: update_dashboard and REST PATCH take ``version`` (409 / conflict
  when stale); the Edit card dialog sends the card's version (409 when stale).
- W3-5: a row-scoped ``@dataset(access="auth")`` capture shows its count only to
  whom it was captured as.
- W3-7: the card routes' OpenAPI responses and REST-neutral errors.
Every test drives the real MCP dispatch, REST view or page view."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.boards import card_version, layout_version
from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
SECRET = {"field": "triggered_by", "op": "contains", "value": "secret-file"}
HIDDEN = {
    "id": "u1",
    "type": "metric",
    "title": "Odd backups",
    "dataset": "smallstack_backups",  # superusers only
    "filter_tree": SECRET,
    "agg": "count",
    "period_field": "created_at",
    "x": 0,
    "y": 0,
    "w": 3,
    "h": 2,
}
NOTE = {"id": "n1", "type": "text", "options": {"markdown": "hello"}, "x": 3, "y": 0, "w": 3, "h": 2}


def _agent(user):
    raw = APIToken.create_token(user=user, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})

    def call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return rest, call


@pytest.fixture
def board():
    d = Dashboard(name="Ownerless", slug="w3-board", layout=[HIDDEN, NOTE])
    d.save()
    return d


@pytest.fixture
def carol():
    return User.objects.create_user("w3-carol", password="x", is_staff=True)  # staff, not superuser


def _stored(cell_id="u1"):
    return Dashboard.objects.get(slug="w3-board").cell(cell_id)


# -- W3-1: a redacted read written back keeps the hidden card --------------------


def test_mcp_read_then_write_back_keeps_the_hidden_cards_filter(board, carol):
    _rest, call = _agent(carol)
    _e, read = call("get_dashboard", slug="w3-board")
    layout = read["layout"]
    assert "secret-file" not in json.dumps(read)
    for cell in layout:
        cell.pop("restricted", None)  # as W3's agent did
    layout[1]["options"] = {"markdown": "changed"}
    is_error, out = call("update_dashboard", slug="w3-board", layout=layout, version=read["version"])
    assert is_error is False, out
    assert _stored()["filter_tree"] == SECRET and _stored("n1")["options"]["markdown"] == "changed"
    assert "secret-file" not in json.dumps(out)  # the write's answer hides it too (W3-6)


def test_rest_read_then_patch_back_keeps_it_and_a_move_is_kept(board, carol):
    rest, _call = _agent(carol)
    read = rest.get(f"/smallstack/api/dashboards/boards/{board.pk}/").json()
    layout = [{**c, "y": 4} if c["id"] == "u1" else c for c in read["layout"]]
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/", json.dumps({"layout": layout}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    assert _stored()["filter_tree"] == SECRET and _stored()["y"] == 4


def test_changing_a_hidden_card_is_refused_on_every_road(board, carol):
    rest, call = _agent(carol)
    _e, read = call("get_dashboard", slug="w3-board")
    layout = [{**c, "filter_tree": {}} if c["id"] == "u1" else c for c in read["layout"]]
    is_error, out = call("update_dashboard", slug="w3-board", layout=layout)
    assert is_error is True and "can't open" in json.dumps(out)
    is_error, out = call("dashboard_update_card", dashboard="w3-board", cell_id="u1", filter_tree={})
    assert is_error is True and out["error"]["code"] == "not_permitted" and "can't open" in out["error"]["message"]
    is_error, out = call("dashboard_update_card", dashboard="w3-board", cell_id="u1", x=6, y=2)
    assert is_error is False and "filter_tree" not in out["cell"], out
    assert _stored()["filter_tree"] == SECRET and _stored()["x"] == 6


def test_the_page_never_shows_the_hidden_definition_and_its_save_keeps_it(board, carol):
    from apps.dashboards.views import DashboardPageView

    page = Client()
    page.force_login(carol)
    html = page.get("/smallstack/dashboards/d/w3-board/").content.decode()
    assert "secret-file" not in html
    editor = DashboardPageView.editor(Dashboard.objects.get(slug="w3-board"), carol)
    body = {"layout": editor["layout"], "version": editor["version"]}
    resp = page.post("/smallstack/dashboards/d/w3-board/layout/", json.dumps(body), "application/json")
    assert resp.status_code == 200, resp.json()
    assert "secret-file" not in resp.content.decode() and _stored()["filter_tree"] == SECRET
    assert page.get("/smallstack/dashboards/d/w3-board/cards/u1/edit/").status_code == 403


def test_a_superuser_still_reads_and_edits_it(board):
    admin = User.objects.create_user("w3-admin", password="x", is_staff=True, is_superuser=True)
    _rest, call = _agent(admin)
    assert "secret-file" in json.dumps(call("get_dashboard", slug="w3-board")[1])
    is_error, out = call("dashboard_update_card", dashboard="w3-board", cell_id="u1", filter_tree={})
    assert is_error is False and _stored()["filter_tree"] == {}


# -- W3-2: whole-layout writes take the version ------------------------------------


def test_a_stale_version_is_a_conflict_on_mcp_and_a_409_on_rest(board, carol):
    rest, call = _agent(carol)
    _e, read = call("get_dashboard", slug="w3-board")
    assert read["version"] == layout_version(Dashboard.objects.get(slug="w3-board").layout)
    call("dashboard_update_card", dashboard="w3-board", cell_id="n1", title="Someone else")
    is_error, out = call("update_dashboard", slug="w3-board", layout=read["layout"], version=read["version"])
    assert is_error is True and out["error"]["code"] == "conflict", out
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"layout": read["layout"], "version": read["version"]}),
        "application/json",
    )
    assert resp.status_code == 409 and "version" in resp.json()["errors"]
    assert _stored("n1")["title"] == "Someone else"


# -- W3-3: the Edit card dialog sends the card's version ---------------------------


def test_the_edit_card_dialog_refuses_a_card_changed_meanwhile(board):
    admin = User.objects.create_user("w3-admin2", password="x", is_staff=True, is_superuser=True)
    page = Client()
    page.force_login(admin)
    opened = page.get("/smallstack/dashboards/d/w3-board/cards/n1/edit/").content.decode()
    version = card_version(_stored("n1"))
    assert version in opened
    _rest, call = _agent(admin)
    call("dashboard_update_card", dashboard="w3-board", cell_id="n1", options={"markdown": "agent"})
    post = {"type": "text", "name": "Mine", "options": json.dumps({"markdown": "person"}), "card_version": version}
    resp = page.post("/smallstack/dashboards/d/w3-board/cards/n1/edit/", post)
    assert resp.status_code == 409 and "changed while you edited it" in resp.content.decode()
    assert _stored("n1")["options"]["markdown"] == "agent"
    post["card_version"] = card_version(_stored("n1"))  # saved again, on purpose
    assert page.post("/smallstack/dashboards/d/w3-board/cards/n1/edit/", post).status_code == 200
    assert _stored("n1")["options"]["markdown"] == "person"


# -- W3-5: a per-person count captured as its maker ---------------------------------


def test_a_row_scoped_auth_dataset_capture_is_shown_only_to_whom_it_was_captured_as():
    from datetime import date

    from apps.calendar.datasets import visible_events
    from apps.calendar.models import Event
    from apps.dashboards.models import GoalList, Metric
    from apps.dashboards.snapshots import DAILY, capture, current_period
    from apps.datasets.registry import dataset
    from apps.datasets.registry import unregister as unregister_dataset

    admin = User.objects.create_user("w35-admin", password="x", is_staff=True, is_superuser=True)
    alice = User.objects.create_user("w35-alice", password="x")
    for n in range(3):
        Event.objects.create(title=f"private {n}", start_date=date(2026, 12, 1), created_by=admin, visibility="private")
    Event.objects.create(title="hers", start_date=date(2026, 12, 1), created_by=alice)
    try:

        @dataset("w35_events", access="auth", columns=["title", "start_date"])
        def w35_events(request=None):
            return visible_events(getattr(request, "user", None))

        Metric.objects.create(key="w35_count", name="Events", dataset="w35_events", agg="count", created_by=admin)
        goals = GoalList.objects.create(
            name="W35",
            slug="w35-goals",
            created_by=admin,
            sections=[
                {"title": "S", "goals": [{"id": "g1", "metric": "w35_count", "target": {"op": ">=", "value": 1}}]}
            ],
        )
        capture(goals, current_period(DAILY), by=admin)
        mine = json.dumps(_agent(admin)[1]("goal_list_history", goal_list="w35-goals", cadence="daily")[1])
        hers = json.dumps(_agent(alice)[1]("goal_list_history", goal_list="w35-goals", cadence="daily")[1])
        assert '"value": 4' in mine
        assert '"value": 4' not in hers and "Captured as someone else" in hers
    finally:
        unregister_dataset("w35_events")


def test_a_shared_hand_entered_metrics_history_is_still_shared():
    from datetime import date

    from apps.dashboards.models import GoalList, Metric, MetricEntry
    from apps.dashboards.snapshots import DAILY, capture, current_period

    admin = User.objects.create_user("w35m-admin", password="x", is_staff=True, is_superuser=True)
    alice = User.objects.create_user("w35m-alice", password="x")
    m = Metric(key="w35_manual", name="CSAT", source="manual", agg="latest", created_by=admin)
    m.save()
    MetricEntry.objects.create(metric=m, date=date.today(), value=91)
    goals = GoalList.objects.create(
        name="W35m",
        slug="w35m-goals",
        created_by=admin,
        sections=[{"title": "S", "goals": [{"id": "g1", "metric": "w35_manual", "target": {"op": ">=", "value": 90}}]}],
    )
    capture(goals, current_period(DAILY), by=admin)
    hers = json.dumps(_agent(alice)[1]("goal_list_history", goal_list="w35m-goals", cadence="daily")[1])
    assert "91" in hers and "Captured as someone else" not in hers


# -- W3-7: the card routes describe their answers; errors name REST too ------------


def test_openapi_answers_and_rest_errors(board, carol, client):
    paths = client.get("/api/schema/openapi.json").json()["paths"]
    add = next(v for k, v in paths.items() if k.endswith("/boards/{slug}/cells/"))["post"]
    assert {"201", "400", "403", "404"} <= set(add["responses"])
    body = add["requestBody"]["content"]["application/json"]["schema"]["properties"]["filter_tree"]
    assert "between" in body["description"]
    rest, _call = _agent(User.objects.create_user("w37-admin", password="x", is_staff=True, is_superuser=True))
    url = "/smallstack/dashboards/api/boards/w3-board/cells/"
    out = rest.post(url, json.dumps({"type": "nope"}), "application/json").json()
    assert "dashboards/api/components/" in out["error"]["message"]
    out = rest.post(url, json.dumps({"type": "text", "w": 13}), "application/json").json()
    assert any(p.startswith("card.w") for p in out["problems"]), out
    out = rest.post(url, json.dumps({"type": "text", "x": -1}), "application/json").json()
    assert out["problems"] == ["card.x: 0–11, not -1"]
