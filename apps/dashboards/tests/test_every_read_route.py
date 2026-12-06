"""Every read route of a Metric, a Component and a Dashboard, for readers who
can't open the data behind them (X1-7 / Y1-4): none may spell out the stored
filter. A member (alice) and a staff member without the dataset's access (carol)
read every HTML page, REST route and MCP tool that shows these objects; the
superuser control must see the filter, so the probe itself is proven to work.
Redaction runs through one helper (``boards.readable_definition``)."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Component, Dashboard, GoalList, Metric, Report
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
NEEDLE = "secret-file-zz"
SOURCE = {
    "dataset": "smallstack_backups",  # superusers only
    "filter_tree": {"field": "triggered_by", "op": "contains", "value": NEEDLE},
    "agg": "count",
    "period_field": "created_at",
}


@pytest.fixture
def world():
    m = Metric(key="rr-odd", name="Odd backups", **SOURCE)
    m.save()
    comp = Component(key="rr-card", name="Odd card", type="metric", **SOURCE)
    comp.save()
    layout = [
        {"id": "i1", "type": "metric", "title": "Inline", **SOURCE, "x": 0, "y": 0, "w": 3, "h": 2},
        {"id": "m1", "type": "metric", "metric": "rr-odd", "x": 3, "y": 0, "w": 3, "h": 2},
        {"id": "k1", "component": "rr-card", "x": 6, "y": 0, "w": 3, "h": 2},
    ]
    board = Dashboard(name="Odd board", slug="rr-board", layout=layout)
    board.save()
    report = Report(name="Odd report", slug="rr-report", items=[{"metric": "rr-odd"}], periods=["mtd"])
    report.save()
    goals = GoalList(
        name="Odd goals",
        slug="rr-goals",
        sections=[{"title": "S", "goals": [{"id": "g1", "metric": "rr-odd", "target": {"op": ">=", "value": 1}}]}],
    )
    goals.save()
    return {"metric": m, "component": comp, "board": board, "report": report, "goals": goals}


def _html_routes(w):
    m, comp, board = w["metric"], w["component"], w["board"]
    return [
        "/smallstack/dashboards/",
        "/smallstack/dashboards/metrics/",
        "/smallstack/dashboards/metrics/?display=table",
        f"/smallstack/dashboards/m/{m.key}/",
        f"/smallstack/dashboards/m/{m.key}/rows/",
        f"/smallstack/dashboards/metrics/{m.pk}/edit/",
        f"/smallstack/dashboards/metrics/{m.pk}/delete/",
        f"/smallstack/dashboards/metrics/new/?from={m.key}",
        "/smallstack/dashboards/components/",
        "/smallstack/dashboards/components/?display=library",
        f"/smallstack/dashboards/components/{comp.pk}/edit/",
        f"/smallstack/dashboards/components/new/?metric={m.key}",
        f"/smallstack/dashboards/components/new/?from={comp.key}",
        "/smallstack/dashboards/boards/",
        f"/smallstack/dashboards/d/{board.slug}/",
        f"/smallstack/dashboards/d/{board.slug}/cards/",
        f"/smallstack/dashboards/d/{board.slug}/digest/",
        f"/smallstack/dashboards/boards/{board.pk}/edit/",
        f"/smallstack/dashboards/boards/{board.pk}/delete/",
        f"/smallstack/dashboards/r/{w['report'].slug}/",
        f"/smallstack/dashboards/r/{w['report'].slug}/print/",
        "/smallstack/dashboards/reports/",
        f"/smallstack/dashboards/g/{w['goals'].slug}/",
        "/smallstack/goals/",
    ]


def _rest_routes(w):
    m, comp, board = w["metric"], w["component"], w["board"]
    return [
        "/smallstack/api/dashboards/metrics/",
        f"/smallstack/api/dashboards/metrics/{m.pk}/",
        "/smallstack/api/dashboards/components/",
        f"/smallstack/api/dashboards/components/{comp.pk}/",
        "/smallstack/api/dashboards/boards/",
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        f"/smallstack/dashboards/api/metrics/{m.key}/value/",
        f"/smallstack/dashboards/api/boards/{board.slug}/values/",
        f"/smallstack/dashboards/api/boards/{board.slug}/cells/i1/",
        f"/smallstack/dashboards/api/reports/{w['report'].slug}/values/",
        f"/smallstack/dashboards/api/goals/{w['goals'].slug}/values/",
    ]


def _mcp_calls(w):
    return [
        ("get_metric", {"key": w["metric"].key}),
        ("list_metrics", {}),
        ("metric_value", {"key": w["metric"].key}),
        ("get_component", {"key": w["component"].key}),
        ("list_components", {}),
        ("get_dashboard", {"slug": w["board"].slug}),
        ("list_dashboards", {}),
        ("dashboard_snapshot", {"dashboard": w["board"].slug}),
        ("report_values", {"report": w["report"].slug}),
        ("goal_list_values", {"goal_list": w["goals"].slug}),
    ]


def _reads(user, w):
    page = Client()
    page.force_login(user)
    raw = APIToken.create_token(user=user, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    out = {}
    for url in _html_routes(w):
        resp = page.get(url)
        out[f"html {url}"] = (resp.status_code, resp.content.decode(errors="replace"))
    for url in _rest_routes(w):
        resp = rest.get(url)
        out[f"rest {url}"] = (resp.status_code, resp.content.decode(errors="replace"))
    for tool, args in _mcp_calls(w):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        resp = rest.post("/mcp", json.dumps(body), content_type="application/json")
        out[f"mcp {tool}"] = (resp.status_code, resp.content.decode(errors="replace"))
    return out


@pytest.mark.parametrize("who", ["member", "staff"])
def test_no_read_route_spells_out_a_filter_the_reader_cant_open(world, who):
    user = User.objects.create_user(f"rr-{who}", password="x", is_staff=(who == "staff"))
    leaks = sorted(name for name, (_status, body) in _reads(user, world).items() if NEEDLE in body)
    assert leaks == [], "\n".join(leaks)


def test_the_superuser_control_sees_it(world):
    admin = User.objects.create_user("rr-admin", password="x", is_staff=True, is_superuser=True)
    reads = _reads(admin, world)
    seen = {name for name, (_status, body) in reads.items() if NEEDLE in body}
    # The probe works: the filter is visible to someone who can open the data on each kind of surface.
    assert {"rest /smallstack/api/dashboards/metrics/", "mcp get_metric", "mcp get_component"} <= seen, seen
    assert any(name.startswith("html ") for name in seen), seen


# -- Z1-5: the sc CLI's --user answers "what this user sees" -------------------------


@pytest.mark.parametrize("model_token", ["metric", "component", "dashboard"])
def test_sc_get_and_ls_as_a_user_hide_what_they_cant_open(world, model_token):
    from io import StringIO

    from django.core.management import call_command

    User.objects.create_user("rr-sc-alice", password="x")
    pk = {"metric": world["metric"].pk, "component": world["component"].pk, "dashboard": world["board"].pk}[model_token]
    token = {
        "metric": "smallstack_dashboards.metric",
        "component": "smallstack_dashboards.component",
        "dashboard": "smallstack_dashboards.dashboard",
    }[model_token]
    as_alice, as_admin = StringIO(), StringIO()
    call_command("sc", "get", token, str(pk), "--user", "rr-sc-alice", "--json", stdout=as_alice)
    call_command("sc", "get", token, str(pk), "--json", stdout=as_admin)
    assert NEEDLE not in as_alice.getvalue() and "restricted" in as_alice.getvalue()
    assert NEEDLE in as_admin.getvalue()  # without --user: the local admin's view, as before
    listed = StringIO()
    call_command("sc", "ls", token, "--user", "rr-sc-alice", "--json", stdout=listed)
    assert NEEDLE not in listed.getvalue()
