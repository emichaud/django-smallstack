"""One card edited in place, and a dashboard's snapshot that says what each card
is and shows (Test Lab evaluation 49: T3-6, T3-7, C3-3, OPS28).

An agent used to read the whole layout, edit it and send it back to change one
card (and could lose a move made on the page meanwhile); and the snapshot gave a
chart, a table or a calendar card no data, nor any card its options or source,
so checking a card meant scraping its HTML. Every test drives the real MCP
dispatch (``POST /mcp``) or the REST view."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

from apps.activity.models import RequestLog
from apps.calendar.models import Event
from apps.dashboards.models import Component, Dashboard, Metric
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_requests"
SOURCE = {"dataset": DS, "filter_tree": {}, "agg": "count", "measure": "", "period_field": "timestamp"}


@pytest.fixture
def staff():
    return User.objects.create_user("edit-staff", password="x", is_staff=True)


@pytest.fixture
def token(staff):
    _obj, raw = APIToken.create_token(user=staff, name="edit", access_level="staff")
    return raw


@pytest.fixture
def rest(token):
    return Client(headers={"authorization": f"Bearer {token}"})


@pytest.fixture
def call(token):
    client = Client(headers={"authorization": f"Bearer {token}"})

    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        resp = client.post("/mcp", json.dumps(body), content_type="application/json")
        out = resp.json()
        assert "result" in out, out
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return _call


@pytest.fixture
def rows():
    for method, status in (("GET", 200), ("GET", 200), ("GET", 500), ("POST", 201), ("DELETE", 204)):
        RequestLog.objects.create(path="/x", method=method, status_code=status, response_time_ms=5)


@pytest.fixture
def board(rows):
    Metric(key="edit_all", name="All requests", **SOURCE).save()
    d = Dashboard(
        name="Edit me",
        slug="edit-me",
        layout=[
            {"id": "n", "type": "metric", "metric": "edit_all", "x": 0, "y": 0, "w": 3, "h": 2},
            {
                "id": "b",
                "type": "bars",
                **SOURCE,
                "options": {"dimension": "method", "limit": 8},
                "x": 3,
                "y": 0,
                "w": 4,
                "h": 3,
            },
            {"id": "t", "type": "text", "options": {"markdown": "hi"}, "x": 7, "y": 0, "w": 3, "h": 2},
        ],
    )
    d.save()
    return d


def _layout(slug="edit-me"):
    return {c["id"]: c for c in Dashboard.objects.get(slug=slug).layout}


# -- T3-6 / OPS28: one card, changed in place --------------------------------


def test_mcp_moves_and_resizes_one_card_leaving_the_rest(call, board):
    before = _layout()
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="t", x=0, y=3, w=6)
    assert is_error is False, out
    after = _layout()
    assert (after["t"]["x"], after["t"]["y"], after["t"]["w"], after["t"]["h"]) == (0, 3, 6, 2)
    assert after["t"]["options"] == {"markdown": "hi"}
    assert after["n"] == before["n"] and after["b"] == before["b"]
    assert out["cell"]["x"] == 0 and out["cell"]["y"] == 3


def test_mcp_merges_options_key_by_key(call, board):
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="b", options={"limit": 1})
    assert is_error is False, out
    assert _layout()["b"]["options"] == {"dimension": "method", "limit": 1}
    is_error, snap = call("dashboard_snapshot", dashboard="edit-me")
    bars = next(c for c in snap["cells"] if c["id"] == "b")
    assert [g["label"] for g in bars["groups"]] == ["GET", "Other"]  # the new limit, read back


def test_mcp_option_set_to_null_is_removed_and_title_null_clears(call, board):
    call("dashboard_update_card", dashboard="edit-me", cell_id="b", title="Methods", options={"order": "label"})
    assert _layout()["b"]["title"] == "Methods" and _layout()["b"]["options"]["order"] == "label"
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="b", title=None, options={"order": None})
    assert is_error is False, out
    assert "title" not in _layout()["b"] and "order" not in _layout()["b"]["options"]


def test_mcp_move_onto_another_card_is_refused_and_nothing_changes(call, board):
    before = Dashboard.objects.get(slug="edit-me").layout
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="t", x=0, y=0)
    assert is_error is True and out["error"]["code"] == "validation_error"
    assert "overlap" in json.dumps(out["error"]["fields"])
    assert Dashboard.objects.get(slug="edit-me").layout == before


def test_mcp_bad_option_is_refused_like_a_layout_write(call, board):
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="b", options={"direction": "sideways"})
    assert is_error is True
    assert any(p.startswith("card.options") and "direction" in p for p in out["error"]["fields"]), out


def test_mcp_switching_to_a_metric_drops_the_own_source(call, board):
    # A gauge is one number, so it may draw a saved metric instead of its own dataset.
    is_error, out = call(
        "dashboard_update_card", dashboard="edit-me", cell_id="b", type="gauge", metric="edit_all", options=None
    )
    assert is_error is False, out
    cell = _layout()["b"]
    assert cell["type"] == "gauge" and cell["metric"] == "edit_all" and "dataset" not in cell


def test_mcp_refuses_unknown_key_missing_cell_and_both_sources(call, board):
    assert call("dashboard_update_card", dashboard="edit-me", cell_id="zz", x=1)[0] is True
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="b", metric="edit_all", dataset=DS)
    assert is_error is True and "not both" in out["error"]["message"]
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id="b")
    assert is_error is True and "at least one" in out["error"]["message"]


def test_mcp_a_saved_cards_design_is_not_edited_through_the_placement(call, board, staff):
    Component(key="edit-comp", name="Saved", type="metric", metric="edit_all").save()
    call("dashboard_add_card", dashboard="edit-me", component="edit-comp", x=0, y=6)
    cell_id = next(c["id"] for c in Dashboard.objects.get(slug="edit-me").layout if c.get("component"))
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id=cell_id, options={"x": 1})
    assert is_error is True and "update_component" in out["error"]["message"]
    is_error, out = call("dashboard_update_card", dashboard="edit-me", cell_id=cell_id, x=6, title="Moved")
    assert is_error is False, out
    cell = _layout()[cell_id]
    assert (cell["x"], cell["title"], cell["component"]) == (6, "Moved", "edit-comp")


def test_mcp_someone_who_may_only_view_is_refused(board):
    viewer = User.objects.create_user("edit-viewer", password="x")
    _obj, raw = APIToken.create_token(user=viewer, name="v", access_level="staff")
    client = Client(headers={"authorization": f"Bearer {raw}"})
    args = {"dashboard": "edit-me", "cell_id": "t", "x": 0, "y": 3}
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "dashboard_update_card", "arguments": args},
    }
    out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
    assert out["result"]["isError"] is True
    assert _layout()["t"]["y"] == 0


def test_rest_patch_changes_one_cell(rest, board):
    resp = rest.patch(
        "/smallstack/dashboards/api/boards/edit-me/cells/t/",
        json.dumps({"y": 4, "options": {"markdown": "bye"}}),
        content_type="application/json",
    )
    assert resp.status_code == 200, resp.json()
    assert _layout()["t"]["y"] == 4 and _layout()["t"]["options"]["markdown"] == "bye"
    got = rest.get("/smallstack/dashboards/api/boards/edit-me/cells/t/").json()
    assert got["markdown"] == "bye" and got["y"] == 4


def test_rest_patch_refusals(rest, board, staff):
    url = "/smallstack/dashboards/api/boards/edit-me/cells/"
    bad = rest.patch(url + "t/", json.dumps({"x": 0, "y": 0}), content_type="application/json")
    assert bad.status_code == 400 and bad.json()["problems"]
    assert rest.patch(url + "nope/", json.dumps({"x": 1}), content_type="application/json").status_code == 404
    _obj, raw = APIToken.create_token(user=staff, name="ro", access_level="readonly")
    ro = Client(headers={"authorization": f"Bearer {raw}"})
    assert ro.patch(url + "t/", json.dumps({"y": 5}), content_type="application/json").status_code == 403
    assert _layout()["t"]["y"] == 0


def test_rest_patch_on_a_session_needs_the_csrf_token(board, staff):
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff)
    resp = client.patch(
        "/smallstack/dashboards/api/boards/edit-me/cells/t/", json.dumps({"y": 5}), content_type="application/json"
    )
    assert resp.status_code == 403 and _layout()["t"]["y"] == 0


# -- C3-3 / T3-7 / OPS28: the snapshot says what each card is and shows -------


def test_snapshot_carries_options_and_the_inline_definition(call, rest, board):
    for cells in (
        call("dashboard_snapshot", dashboard="edit-me")[1]["cells"],
        rest.get("/smallstack/dashboards/api/boards/edit-me/values/").json()["cells"],
    ):
        bars = next(c for c in cells if c["id"] == "b")
        assert bars["options"] == {"dimension": "method", "limit": 8}
        assert (bars["dataset"], bars["agg"], bars["period_field"], bars["filter_tree"]) == (
            DS,
            "count",
            "timestamp",
            {},
        )
        number = next(c for c in cells if c["id"] == "n")
        assert number["metric"] == "edit_all" and "filter_tree" not in number


def test_snapshot_gives_a_bar_charts_groups(call, board):
    bars = next(c for c in call("dashboard_snapshot", dashboard="edit-me")[1]["cells"] if c["id"] == "b")
    by_label = {g["label"]: g["value"] for g in bars["groups"]}
    assert by_label == {"GET": 3, "POST": 1, "DELETE": 1}
    assert bars["dimension"] == "method" and bars["total"]["value"] == 5


def test_snapshot_gives_a_trends_series_and_a_tables_rows(call, board):
    _e, trend = call(
        "dashboard_add_card",
        dashboard="edit-me",
        type="trend",
        **{**SOURCE, "filter_tree": {"field": "method", "op": "=", "value": "DELETE"}},
        options={"grain": "day"},
    )
    _e, table = call(
        "dashboard_add_card",
        dashboard="edit-me",
        type="table",
        **{**SOURCE, "filter_tree": {"field": "method", "op": "=", "value": "DELETE"}},
    )
    cells = {c["id"]: c for c in call("dashboard_snapshot", dashboard="edit-me")[1]["cells"]}
    tr, tb = cells[trend["cell"]["id"]], cells[table["cell"]["id"]]
    series = tr["series"]
    assert tr["grain"] == "day" and sum(p["value"] for p in series) == 1 and series[-1]["partial"] is True
    assert tb["total"] == 1 and len(tb["rows"]) == 1
    method_col = [c["name"] for c in tb["columns"]].index("method")
    assert tb["rows"][0][method_col] == "DELETE"


def test_trend_bounds_are_one_format_with_rows_or_without(call, board):
    # V3-4: a bucket with rows gave the database's datetime bound, an empty one a date.
    _e, added = call("dashboard_add_card", dashboard="edit-me", type="trend", **SOURCE, options={"grain": "day"})
    cells = call("dashboard_snapshot", dashboard="edit-me", period="last_7")[1]["cells"]
    series = next(c for c in cells if c["id"] == added["cell"]["id"])["series"]
    assert any(p["value"] for p in series) and any(not p["value"] for p in series), series
    assert all(len(p["lo"]) == 10 and len(p["hi"]) == 10 for p in series), series


def test_snapshot_gives_a_calendar_cards_events(call, board):
    today = timezone.localdate()
    Event.objects.create(title="Patch night", start_date=today + timedelta(days=2), all_day=True)
    Event.objects.create(title="Far off", start_date=today + timedelta(days=200), all_day=True)
    is_error, out = call(
        "dashboard_add_card", dashboard="edit-me", type="calendar", options={"calendars": "smallstack_events"}
    )
    assert is_error is False, out
    cells = call("dashboard_snapshot", dashboard="edit-me")[1]["cells"]
    cal = next(c for c in cells if c["id"] == out["cell"]["id"])
    assert cal["options"]["calendars"] == "smallstack_events" and cal["mode"] == "upcoming"
    assert [e["title"] for e in cal["events"]] == ["Patch night"]


def test_snapshot_never_shows_a_chart_its_viewer_may_not_read(board):
    member = User.objects.create_user("edit-member", password="x")
    board.shared_with_everyone = True
    board.save()
    _obj, raw = APIToken.create_token(user=member, name="m", access_level="staff")
    client = Client(headers={"authorization": f"Bearer {raw}"})
    cells = client.get("/smallstack/dashboards/api/boards/edit-me/values/").json()["cells"]
    bars = next(c for c in cells if c["id"] == "b")
    assert bars.get("restricted") is True and "groups" not in bars


# -- C3-4: a list row is enough to draw from ----------------------------------


def test_rest_and_mcp_list_rows_carry_the_definition(rest, call, board):
    Metric.objects.filter(key="edit_all").update(description="Every request")
    metrics = rest.get("/smallstack/api/dashboards/metrics/").json()["results"]
    row = next(m for m in metrics if m["key"] == "edit_all")
    assert row["description"] == "Every request" and row["filter_tree"] == {} and row["period_field"] == "timestamp"
    assert "measure" in row
    boards = rest.get("/smallstack/api/dashboards/boards/").json()["results"]
    row = next(b for b in boards if b["slug"] == "edit-me")
    assert [c["id"] for c in row["layout"]] == ["n", "b", "t"] and "description" in row
    _e, listed = call("list_dashboards")
    rows = listed.get("results", listed)
    assert next(b for b in rows if b["slug"] == "edit-me")["layout"][1]["type"] == "bars"


# -- REF25: the Add card dialog has no fields it can never show --------------------


def test_the_add_card_dialog_has_no_dead_group_by_fields(board, staff):
    from pathlib import Path

    from django.conf import settings

    client = Client()
    client.force_login(staff)
    html = client.get("/smallstack/dashboards/d/edit-me/").content.decode()
    assert 'id="dash-add-dialog"' in html
    assert 'id="dash-add-dimension"' not in html and 'name="limit"' not in html
    js = (Path(settings.BASE_DIR) / "apps/dashboards/static/dashboards/js/dashboard.js").read_text()
    assert "dash-add-dimension" not in js and "loadDimensions" not in js


# -- T1-13: a table card shows choice labels, as the grouped card does ---------------


def test_a_table_card_shows_choice_labels_like_the_grouped_card(call, staff):
    from datetime import date

    Event.objects.create(title="Quiet", start_date=date(2026, 12, 1), visibility="private")
    events = {"dataset": "smallstack_events", "filter_tree": {}, "agg": "count", "period_field": "start_date"}
    layout = [
        {"id": "tb", "type": "table", **events, "options": {"drilldown": {"columns": ["title", "visibility"]}}},
        {"id": "gr", "type": "metric_group", **events, "options": {"dimension": "visibility"}, "x": 6, "y": 0},
    ]
    Dashboard(name="Labels", slug="labels", layout=layout).save()
    client = Client()
    client.force_login(staff)
    html = client.get("/smallstack/dashboards/d/labels/cells/tb/?period=all").content.decode()
    assert "Only me (and staff)" in html and ">private<" not in html
    cells = {c["id"]: c for c in call("dashboard_snapshot", dashboard="labels", period="all")[1]["cells"]}
    assert cells["tb"]["rows"] == [["Quiet", "Only me (and staff)"]]
    assert [g["label"] for g in cells["gr"]["groups"]] == ["Only me (and staff)"]
