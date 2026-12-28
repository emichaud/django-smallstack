"""Final gate (X1): a saved metric or card over data the reader can't open
reads without its filter (X1-7), the hidden-card refusal names only what was
changed (X1-6), a writer can't place or re-source a card over data they can't
read (X1-8), and a card's problems sit under ``problems`` (X1-9). Real MCP and
REST roads."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Component, Dashboard, Metric
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
SECRET = {"field": "triggered_by", "op": "contains", "value": "secret-file"}
HIDDEN_SOURCE = {"dataset": "smallstack_backups", "filter_tree": SECRET, "agg": "count", "period_field": "created_at"}


def _agent(user):
    raw = APIToken.create_token(user=user, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})

    def call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return rest, call


@pytest.fixture
def carol():
    return User.objects.create_user("x17-carol", password="x", is_staff=True)  # staff, not superuser


@pytest.fixture
def admin():
    return User.objects.create_user("x17-admin", password="x", is_staff=True, is_superuser=True)


def test_a_metric_and_a_card_over_data_you_cant_open_read_without_their_filter(carol, admin):
    m = Metric(key="x17-odd", name="Odd backups", **HIDDEN_SOURCE)
    m.save()
    Component(key="x17-card", name="Odd card", type="metric", **HIDDEN_SOURCE).save()
    rest, call = _agent(carol)
    reads = {
        "get_metric": call("get_metric", key="x17-odd")[1],
        "list_metrics": call("list_metrics")[1],
        "rest_metric": rest.get(f"/smallstack/api/dashboards/metrics/{m.pk}/").json(),
        "metric_value": call("metric_value", key="x17-odd")[1],
        "get_component": call("get_component", key="x17-card")[1],
        "list_components": call("list_components")[1],
    }
    for name, body in reads.items():
        assert "secret-file" not in json.dumps(body), name
    assert reads["get_metric"]["restricted"] is True and reads["metric_value"]["restricted"] is True
    assert reads["get_component"]["restricted"] is True
    _rest, admin_call = _agent(admin)
    assert "secret-file" in json.dumps(admin_call("get_metric", key="x17-odd")[1])
    assert "secret-file" in json.dumps(admin_call("metric_value", key="x17-odd")[1])


def test_the_hidden_card_refusal_names_only_what_was_changed(carol):
    cell = {"id": "u1", "type": "metric", "title": "Odd", **HIDDEN_SOURCE, "x": 0, "y": 0, "w": 3, "h": 2}
    Dashboard(name="X16", slug="x16", layout=[cell]).save()
    _rest, call = _agent(carol)
    _e, read = call("get_dashboard", slug="x16")
    layout = [{**c, "title": "Renamed"} for c in read["layout"]]
    is_error, out = call("update_dashboard", slug="x16", layout=layout)
    assert is_error is True
    assert "(you sent title)" in json.dumps(out), out


def test_a_card_over_data_the_writer_cant_read_is_refused_on_every_road(carol):
    Dashboard(name="X18", slug="x18", layout=[]).save()
    secret_metric = Metric(key="x18-odd", name="Odd", **HIDDEN_SOURCE)
    secret_metric.save()
    rest, call = _agent(carol)
    is_error, out = call("dashboard_add_card", dashboard="x18", type="metric", **HIDDEN_SOURCE)
    assert is_error is True and out["error"]["code"] == "not_permitted" and "can't open" in out["error"]["message"]
    resp = rest.post(
        "/smallstack/dashboards/api/boards/x18/cells/",
        json.dumps({"type": "metric", "metric": "x18-odd"}),
        "application/json",
    )
    assert resp.status_code == 400 and "can't open" in resp.json()["error"]["message"]
    call("dashboard_add_card", dashboard="x18", type="text", id="t1", options={"markdown": "hi"})
    is_error, out = call(
        "dashboard_add_card", dashboard="x18", type="metric", id="m1", dataset="smallstack_requests", agg="count"
    )
    assert is_error is False, out
    is_error, out = call("dashboard_update_card", dashboard="x18", cell_id="m1", metric="x18-odd")
    assert is_error is True and out["error"]["code"] == "not_permitted" and "can't open" in out["error"]["message"]
    _e, read = call("get_dashboard", slug="x18")
    layout = [*read["layout"], {"id": "u9", "type": "metric", **HIDDEN_SOURCE, "x": 6, "y": 4, "w": 3, "h": 2}]
    is_error, out = call("update_dashboard", slug="x18", layout=layout)
    assert is_error is True and "can't open" in json.dumps(out)
    assert {c["id"] for c in Dashboard.objects.get(slug="x18").layout} == {"t1", "m1"}


def test_a_broken_saved_metric_cards_reason_is_under_problems(admin):
    m = Metric(key="x19-gone", name="Gone", dataset="smallstack_requests", agg="count")
    m.save()
    Metric.objects.filter(pk=m.pk).update(filter_tree={"field": "no_such_column", "op": "=", "value": 1})
    Dashboard(
        name="X19",
        slug="x19",
        layout=[{"id": "g", "type": "metric", "metric": "x19-gone", "x": 0, "y": 0, "w": 3, "h": 2}],
    ).save()
    _rest, call = _agent(admin)
    cell = call("dashboard_snapshot", dashboard="x19")[1]["cells"][0]
    assert cell["problems"] and cell["problems"] == cell["result"]["problems"]


# -- X2: the Edit card dialog's refusals keep what was typed; broken cards rename ----

REQ = {"dataset": "smallstack_requests", "agg": "count", "period_field": "timestamp"}


def test_a_conflict_reopens_the_dialog_with_the_dataset_and_filter_typed(admin):
    # X2-1: the re-rendered form lost the card's own source, so Save again was a 422.
    from apps.dashboards.boards import card_version

    tree0 = {"field": "status_code", "op": ">=", "value": 400}
    cell = {"id": "c1", "type": "metric", **REQ, "filter_tree": tree0, "x": 0, "y": 0, "w": 3, "h": 2}
    Dashboard(name="X21", slug="x21", layout=[cell]).save()
    page = Client()
    page.force_login(admin)
    version = card_version(Dashboard.objects.get(slug="x21").cell("c1"))
    _rest, call = _agent(admin)
    call(
        "dashboard_update_card",
        dashboard="x21",
        cell_id="c1",
        filter_tree={"field": "status_code", "op": ">=", "value": 500},
    )
    typed_tree = {"field": "status_code", "op": ">=", "value": 404}
    post = {
        "type": "metric",
        "name": "Mine",
        "metric": "",
        **REQ,
        "filter_tree": json.dumps(typed_tree),
        "options": "{}",
    }
    resp = page.post("/smallstack/dashboards/d/x21/cards/c1/edit/", {**post, "card_version": version})
    html = resp.content.decode()
    assert resp.status_code == 409
    assert 'value="smallstack_requests" selected' in html or "smallstack_requests" in html
    import re

    tree_input = re.search(r'name="filter_tree"[^>]*>', html).group(0)
    assert "404" in tree_input and "500" not in tree_input  # the filter the person built, not the agent's
    newest = card_version(Dashboard.objects.get(slug="x21").cell("c1"))
    assert newest in html  # Save again saves against the newest version
    resp = page.post("/smallstack/dashboards/d/x21/cards/c1/edit/", {**post, "card_version": newest})
    assert resp.status_code == 200, resp.content.decode()[:500]
    saved = Dashboard.objects.get(slug="x21").cell("c1")
    assert saved["filter_tree"] == typed_tree and saved["title"] == "Mine"


def test_the_menu_offers_no_edit_card_on_a_card_you_cant_read(carol):
    # X2-5
    cell = {"id": "u1", "type": "metric", "title": "Odd", **HIDDEN_SOURCE, "x": 0, "y": 0, "w": 3, "h": 2}
    Dashboard(
        name="X25",
        slug="x25",
        layout=[cell, {"id": "n1", "type": "text", "options": {"markdown": "hi"}, "x": 3, "y": 0, "w": 3, "h": 2}],
    ).save()
    page = Client()
    page.force_login(carol)
    html = page.get("/smallstack/dashboards/d/x25/").content.decode()
    assert "/cards/n1/edit/" in html and "/cards/u1/edit/" not in html


def test_a_broken_card_can_be_renamed_on_every_road(admin):
    # X2-9: its own card with a refused filter could be moved, not retitled.
    bad = {"field": "start_time", "op": "=", "value": "25:00"}
    d = Dashboard(name="X29", slug="x29", layout=[])
    d.save()
    ev = {"dataset": "smallstack_events", "agg": "count", "measure": "", "period_field": "start_date"}
    cell = {"id": "b3", "type": "metric", **ev, "filter_tree": bad, "options": {}, "x": 0, "y": 0, "w": 3, "h": 2}
    Dashboard.objects.filter(pk=d.pk).update(layout=[cell])
    rest, call = _agent(admin)
    resp = rest.patch(
        "/smallstack/dashboards/api/boards/x29/cells/b3/", json.dumps({"title": "Late"}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    is_error, out = call("dashboard_update_card", dashboard="x29", cell_id="b3", title="Later")
    assert is_error is False, out
    page = Client()
    page.force_login(admin)
    post = {"type": "metric", "name": "Latest", "metric": "", **ev, "filter_tree": json.dumps(bad), "options": "{}"}
    resp = page.post("/smallstack/dashboards/d/x29/cards/b3/edit/", post)
    assert resp.status_code == 200, resp.content.decode()[:400]
    stored = Dashboard.objects.get(slug="x29").cell("b3")
    assert stored["title"] == "Latest" and stored["filter_tree"] == bad


# -- Y1-5: a card by saved-card key over data the writer can't read --------------------


def test_a_saved_card_over_data_the_writer_cant_read_is_refused_on_every_road(carol):
    Component(key="y15-card", name="Odd card", type="metric", **HIDDEN_SOURCE).save()
    Dashboard(name="Y15", slug="y15", layout=[]).save()
    rest, call = _agent(carol)
    is_error, out = call("dashboard_add_card", dashboard="y15", component="y15-card")
    assert is_error is True and out["error"]["code"] == "not_permitted", out
    assert "can't open" in out["error"]["message"], out
    resp = rest.post(
        "/smallstack/dashboards/api/boards/y15/cells/", json.dumps({"component": "y15-card"}), "application/json"
    )
    assert resp.status_code == 400 and "can't open" in resp.json()["error"]["message"]
    placed = {"id": "k1", "component": "y15-card", "x": 0, "y": 0, "w": 3, "h": 2}
    is_error, out = call("update_dashboard", slug="y15", layout=[placed])
    assert is_error is True and "can't open" in json.dumps(out)
    page = Client()
    page.force_login(carol)
    resp = page.post("/smallstack/dashboards/d/y15/layout/", json.dumps({"layout": [placed]}), "application/json")
    assert resp.status_code == 400 and "can't open" in json.dumps(resp.json())
    assert Dashboard.objects.get(slug="y15").layout == []
