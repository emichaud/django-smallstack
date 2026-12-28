"""Another scope's key reads as missing on every write and preview, word for
word, and a write is judged as the person making it (evaluation 56, T2-3..T2-7,
T2-10). Driven over the real MCP endpoint, the REST API and the pages."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.test import Client

from apps.activity.models import RequestLog
from apps.dashboards.models import Component, Dashboard, GoalList, Metric, Playlist, Report
from apps.datasets import registry
from apps.datasets.registry import DatasetDef
from apps.smallstack import scopes
from apps.smallstack.models import APIToken
from apps.smallstack.scopes import set_scope_policy

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture(autouse=True)
def datasets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("red", "blue"):
        dfn = DatasetDef(key=f"p_{name}", fn=lambda: RequestLog.objects.all(), access="auth", scope=name)
        monkeypatch.setitem(registry._dataset_registry, dfn.key, dfn)
    open_dfn = DatasetDef(key="p_open", fn=lambda: RequestLog.objects.all(), access="auth")
    monkeypatch.setitem(registry._dataset_registry, open_dfn.key, open_dfn)


@pytest.fixture(autouse=True)
def policy(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Everyone sees the scope their username starts with; only a superuser
    sees all. Staff are limited too, so "staff outside red" exists."""
    monkeypatch.setattr(scopes, "_policy", None)
    set_scope_policy(lambda u: None if u.is_superuser else frozenset({u.get_username().split("-")[0]}))
    yield
    set_scope_policy(None)


@pytest.fixture
def admin() -> Any:
    return User.objects.create_superuser("admin-x", password="x")


@pytest.fixture
def blue() -> Any:
    """Staff, in blue only: may edit everyone's rows, may not see red."""
    return User.objects.create_user("blue-staff", password="x", is_staff=True)


@pytest.fixture
def red_rows(admin: Any) -> dict[str, Any]:
    metric = Metric.objects.create(key="red_m", name="Red secret metric", dataset="p_red", agg="count")
    card = Component.objects.create(key="red_c", name="Red secret card", type="metric", metric=metric.key)
    board = Dashboard.objects.create(
        slug="red-b",
        name="Red board",
        layout=[{"id": "a", "type": "metric", "metric": "red_m", "x": 0, "y": 0, "w": 3, "h": 2}],
    )
    assert metric.scope == card.scope == board.scope == "red"
    return {"metric": metric, "card": card, "board": board}


def rpc(user: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    _obj, raw = APIToken.create_token(user=user, name="p", access_level="staff")
    client = Client(SERVER_NAME="localhost", headers={"authorization": f"Bearer {raw}"})
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp", json.dumps(body), content_type="application/json").json()


def call(user: Any, tool: str, **arguments: Any) -> Any:
    reply = rpc(user, "tools/call", {"name": tool, "arguments": arguments})
    assert "result" in reply, reply
    return json.loads(reply["result"]["content"][0]["text"])


def same_answer(red: Any, missing: Any, red_key: str, missing_key: str) -> None:
    """The two answers are identical once each names its own key."""
    a = json.dumps(red, sort_keys=True).replace(red_key, "<key>")
    b = json.dumps(missing, sort_keys=True).replace(missing_key, "<key>")
    assert a == b, f"\nred:     {a}\nmissing: {b}"


# T2-4 -- dashboards: another scope's metric or saved card reads as missing


def test_placing_another_scopes_metric_on_a_new_dashboard_reads_as_missing(blue: Any, red_rows: Any) -> None:
    cell = {"id": "a", "type": "metric", "x": 0, "y": 0, "w": 3, "h": 2}
    red = call(blue, "create_dashboard", name="B1", slug="b1", layout=[{**cell, "metric": "red_m"}])
    missing = call(blue, "create_dashboard", name="B1", slug="b1", layout=[{**cell, "metric": "nope_m"}])
    assert "no metric" in json.dumps(missing)
    same_answer(red, missing, "red_m", "nope_m")
    assert not Dashboard.objects.filter(slug="b1").exists()


def test_placing_another_scopes_saved_card_reads_as_missing(blue: Any, red_rows: Any) -> None:
    place = {"id": "a", "x": 0, "y": 0, "w": 3, "h": 2}
    red = call(blue, "create_dashboard", name="B2", slug="b2", layout=[{**place, "component": "red_c"}])
    missing = call(blue, "create_dashboard", name="B2", slug="b2", layout=[{**place, "component": "nope_c"}])
    same_answer(red, missing, "red_c", "nope_c")
    assert "can't open" not in json.dumps(red)


def test_adding_another_scopes_metric_to_a_board_reads_as_missing(blue: Any, red_rows: Any) -> None:
    Dashboard.objects.create(slug="blue-own", name="Blue own", owner=blue)
    red = call(blue, "dashboard_add_card", dashboard="blue-own", type="metric", metric="red_m")
    missing = call(blue, "dashboard_add_card", dashboard="blue-own", type="metric", metric="nope_m")
    same_answer(red, missing, "red_m", "nope_m")
    assert Dashboard.objects.get(slug="blue-own").layout == []


def test_rest_cells_route_answers_the_same(blue: Any, red_rows: Any) -> None:
    board = Dashboard.objects.create(slug="blue-rest", name="Blue rest", owner=blue)
    _obj, raw = APIToken.create_token(user=blue, name="r", access_level="staff")
    client = Client(SERVER_NAME="localhost", headers={"authorization": f"Bearer {raw}"})
    url = f"/smallstack/dashboards/api/boards/{board.slug}/cells/"
    red = client.post(url, json.dumps({"type": "metric", "metric": "red_m"}), content_type="application/json")
    missing = client.post(url, json.dumps({"type": "metric", "metric": "nope_m"}), content_type="application/json")
    assert red.status_code == missing.status_code
    same_answer(red.json(), missing.json(), "red_m", "nope_m")


# T2-3 / T2-5 -- previews


def test_card_preview_of_another_scopes_metric_reads_as_missing(blue: Any, red_rows: Any) -> None:
    red = call(blue, "card_preview", type="metric", metric="red_m")
    missing = call(blue, "card_preview", type="metric", metric="nope_m")
    assert "Red secret metric" not in json.dumps(red)
    same_answer(red, missing, "red_m", "nope_m")


def test_card_preview_over_rest_reads_as_missing(blue: Any, red_rows: Any) -> None:
    web = Client(SERVER_NAME="localhost")
    web.force_login(blue)
    url = "/smallstack/dashboards/api/card-preview/"
    red = web.post(url, json.dumps({"type": "metric", "metric": "red_m"}), content_type="application/json")
    missing = web.post(url, json.dumps({"type": "metric", "metric": "nope_m"}), content_type="application/json")
    assert b"Red secret metric" not in red.content
    assert red.status_code == missing.status_code
    same_answer(red.json(), missing.json(), "red_m", "nope_m")


def test_metric_preview_of_a_rate_over_another_scopes_metric_reads_as_missing(blue: Any, red_rows: Any) -> None:
    Metric.objects.create(key="open_n", name="Open", dataset="p_open", agg="count")
    red = call(blue, "metric_preview", source="rate", numerator="red_m", denominator="open_n")
    missing = call(blue, "metric_preview", source="rate", numerator="nope_m", denominator="open_n")
    same_answer(red, missing, "red_m", "nope_m")


# T2-7 -- the writer is whoever edits, not whoever made the row


@pytest.fixture
def admins_rows(admin: Any) -> dict[str, Any]:
    """Everyone's goal list, report and playlist the superuser made."""
    Metric.objects.create(key="open_n", name="Open", dataset="p_open", agg="count")
    board = Dashboard.objects.create(slug="open-b", name="Open board", layout=[])
    goal = {"id": "g", "metric": "open_n", "target": {"op": ">=", "value": 1}}
    return {
        "goal_list": GoalList.objects.create(
            slug="adm-gl", name="Adm gl", created_by=admin, sections=[{"title": "S", "goals": [goal]}]
        ),
        "report": Report.objects.create(slug="adm-rep", name="Adm rep", created_by=admin, items=[{"metric": "open_n"}]),
        "playlist": Playlist.objects.create(
            slug="adm-pl", name="Adm pl", created_by=admin, items=[{"dashboard": board.slug}]
        ),
    }


def test_staff_outside_a_scope_cant_pull_an_everyones_goal_list_into_it(
    blue: Any, red_rows: Any, admins_rows: Any
) -> None:
    target = {"op": ">=", "value": 1}
    red = call(blue, "goal_list_add_goal", goal_list="adm-gl", metric="red_m", target=target)
    missing = call(blue, "goal_list_add_goal", goal_list="adm-gl", metric="nope_m", target=target)
    same_answer(red, missing, "red_m", "nope_m")
    gl = GoalList.objects.get(slug="adm-gl")
    assert gl.scope == "" and gl.metric_keys() == {"open_n"}


def test_staff_outside_a_scope_cant_pull_an_everyones_report_into_it(
    blue: Any, red_rows: Any, admins_rows: Any
) -> None:
    red = call(blue, "update_report", slug="adm-rep", items=[{"metric": "open_n"}, {"metric": "red_m"}])
    missing = call(blue, "update_report", slug="adm-rep", items=[{"metric": "open_n"}, {"metric": "nope_m"}])
    same_answer(red, missing, "red_m", "nope_m")
    report = Report.objects.get(slug="adm-rep")
    assert report.scope == "" and report.metric_keys() == ["open_n"]


def test_staff_outside_a_scope_cant_pull_an_everyones_playlist_into_it(
    blue: Any, red_rows: Any, admins_rows: Any
) -> None:
    items = [{"dashboard": "open-b"}]
    red = call(blue, "update_playlist", slug="adm-pl", items=[*items, {"dashboard": "red-b"}])
    missing = call(blue, "update_playlist", slug="adm-pl", items=[*items, {"dashboard": "nope-b"}])
    same_answer(red, missing, "red-b", "nope-b")
    assert Playlist.objects.get(slug="adm-pl").scope == ""


def test_someone_in_the_scope_still_adopts_it(admins_rows: Any, red_rows: Any) -> None:
    """The adoption rule itself stands: an editor who sees red moves the row in."""
    red_staff = User.objects.create_user("red-staff", password="x", is_staff=True)
    out = call(red_staff, "update_report", slug="adm-rep", items=[{"metric": "open_n"}, {"metric": "red_m"}])
    assert "error" not in out, out
    assert Report.objects.get(slug="adm-rep").scope == "red"


def test_a_cascade_is_validated_as_the_rows_own_not_the_editor(admin: Any, red_rows: Any) -> None:
    """A saved card's edit re-saves each board placing it as that board's write."""
    open_m = Metric.objects.create(key="open_n", name="Open", dataset="p_open", agg="count")
    card = Component.objects.create(key="open_c", name="Open card", type="metric", metric=open_m.key)
    board = Dashboard.objects.create(
        slug="red-b2",
        name="Red board 2",
        created_by=admin,
        layout=[
            {"id": "a", "type": "metric", "metric": "red_m", "x": 0, "y": 0, "w": 3, "h": 2},
            {"id": "b", "component": "open_c", "x": 3, "y": 0, "w": 3, "h": 2},
        ],
    )
    assert board.scope == "red"
    blue_staff = User.objects.create_user("blue-staff2", password="x", is_staff=True)
    with scopes.writing_as(blue_staff):
        card.name = "Open card renamed"
        card.save()
    cell = next(c for c in Dashboard.objects.get(pk=board.pk).layout if c["id"] == "b")
    assert cell.get("name") == "Open card renamed"


# T2-6 -- a scope refusal is a validation error everywhere, never a crash


def test_scope_refusals_carry_a_message_dict(red_rows: Any) -> None:
    Dashboard.objects.create(slug="mix", name="Mix")
    Metric.objects.create(key="blue_m", name="Blue", dataset="p_blue", agg="count")
    board = Dashboard(
        slug="mix2",
        name="Mix",
        layout=[
            {"id": "a", "type": "metric", "metric": "red_m", "x": 0, "y": 0, "w": 3, "h": 2},
            {"id": "b", "type": "metric", "metric": "blue_m", "x": 3, "y": 0, "w": 3, "h": 2},
        ],
    )
    with pytest.raises(ValidationError) as caught:
        board.full_clean()
    assert caught.value.message_dict[NON_FIELD_ERRORS] == [
        "This uses data from more than one scope; one row can use only one."
    ]


@pytest.fixture
def blank_in_blank(admin: Any) -> dict[str, Any]:
    """An everyone's dashboard in an everyone's playlist, showing an everyone's
    goal list: none of them may take a scope."""
    Metric.objects.create(key="open_n", name="Open", dataset="p_open", agg="count")
    goal = {"id": "g", "metric": "open_n", "target": {"op": ">=", "value": 1}}
    gl = GoalList.objects.create(slug="blank-gl", name="Blank gl", sections=[{"title": "S", "goals": [goal]}])
    board = Dashboard.objects.create(
        slug="blank-b",
        name="Blank",
        layout=[{"id": "g", "type": "goals", "options": {"goal_list": gl.slug}, "x": 0, "y": 0, "w": 6, "h": 3}],
    )
    Playlist.objects.create(slug="blank-pl", name="Blank pl", items=[{"dashboard": board.slug}])
    return {"board": board, "goal_list": gl}


def test_layout_save_refused_by_scope_is_a_400_not_a_500(admin: Any, red_rows: Any, blank_in_blank: Any) -> None:
    web = Client(SERVER_NAME="localhost", raise_request_exception=False)
    web.force_login(admin)
    board = blank_in_blank["board"]
    layout = [*board.layout, {"id": "z", "type": "metric", "metric": "red_m", "x": 0, "y": 4, "w": 3, "h": 2}]
    r = web.post(f"/smallstack/dashboards/d/{board.slug}/layout/", json.dumps({"layout": layout}), "application/json")
    assert r.status_code == 400, r.content[:300]
    assert "Everyone can see this" in json.dumps(r.json())
    board.refresh_from_db()
    assert board.scope == "" and len(board.layout) == 1


def test_add_goal_refused_by_scope_is_a_form_error_not_a_500(
    admin: Any, red_rows: Any, blank_in_blank: Any
) -> None:
    web = Client(SERVER_NAME="localhost", raise_request_exception=False)
    web.force_login(admin)
    r = web.post(
        "/smallstack/dashboards/goals/add/", {"metric": "red_m", "goal_list": "blank-gl", "op": ">=", "value": "1"}
    )
    assert r.status_code == 200, r.status_code
    assert b"Everyone can see this" in r.content
    assert GoalList.objects.get(slug="blank-gl").metric_keys() == {"open_n"}


def test_goal_list_add_goal_refused_by_scope_is_a_validation_error(
    admin: Any, red_rows: Any, blank_in_blank: Any
) -> None:
    reply = rpc(
        admin,
        "tools/call",
        {
            "name": "goal_list_add_goal",
            "arguments": {"goal_list": "blank-gl", "metric": "red_m", "target": {"op": ">=", "value": 1}},
        },
    )
    assert "error" not in reply, reply  # not -32603
    out = json.loads(reply["result"]["content"][0]["text"])
    assert out["error"]["code"] == "validation_error"
    assert "Everyone can see this" in json.dumps(out)


# T2-10 -- sharing with someone outside the scope reads as an unknown name


def test_sharing_with_someone_outside_the_scope_reads_as_an_unknown_name(red_rows: Any) -> None:
    red_user = User.objects.create_user("red-owner", password="x")
    User.objects.create_user("blue-person", password="x")
    User.objects.create_user("red-friend", password="x")
    board = Dashboard.objects.create(slug="red-own", name="Red own", owner=red_user, layout=[])
    board.layout = [{"id": "a", "type": "metric", "metric": "red_m", "x": 0, "y": 0, "w": 3, "h": 2}]
    board.save()
    assert board.scope == "red"
    out = call(red_user, "dashboard_share", dashboard="red-own", add=["blue-person", "red-friend", "no-such-user"])
    assert out["added"] == ["red-friend"]
    assert out["unknown"] == ["blue-person", "no-such-user"]
    assert "'blue-person'" in out["warning"] and "'no-such-user'" in out["warning"]
    assert list(board.shared_with.values_list("username", flat=True)) == ["red-friend"]
