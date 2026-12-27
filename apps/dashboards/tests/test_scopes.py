"""Scopes: rows only some people may know about (``apps.smallstack.scopes``)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from apps.activity.models import RequestLog
from apps.dashboards.boards import set_sharing
from apps.dashboards.models import Component, Dashboard, GoalList, Metric, Playlist, Report
from apps.dashboards.templatetags.dashboard_tags import report_metric_choices
from apps.datasets import registry
from apps.datasets.registry import DatasetDef, get_def, user_may_read
from apps.notifications.models import Notification
from apps.smallstack import scopes
from apps.smallstack.scopes import scopes_for, set_scope_policy, working_in

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def datasets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("red", "blue"):
        dfn = DatasetDef(key=f"t_{name}", fn=lambda: RequestLog.objects.all(), access="auth", scope=name)
        monkeypatch.setitem(registry._dataset_registry, dfn.key, dfn)


@pytest.fixture(autouse=True)
def no_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with no policy, and put back whatever a project installed (in its
    AppConfig.ready) afterwards, so later tests still run under it."""
    monkeypatch.setattr(scopes, "_policy", None)


@pytest.fixture
def policy() -> Iterator[None]:
    """Everyone sees the scope their username starts with; staff see all."""
    set_scope_policy(lambda user: None if user.is_staff else frozenset({user.username.split("-")[0]}))
    yield
    set_scope_policy(None)


def user(name: str, **extra: Any) -> Any:
    return get_user_model().objects.create_user(name, password="x", **extra)


def cell(metric: str, x: int = 0) -> dict[str, Any]:
    return {"id": f"c{x}", "type": "metric", "metric": metric, "x": x, "y": 0, "w": 3, "h": 2}


def rows(name: str) -> list[Any]:
    """One of each kind, given no scope: each takes it from what it draws on."""
    metric = Metric.objects.create(key=f"{name}_m", name=f"{name} metric", dataset=f"t_{name}", agg="count")
    board = Dashboard.objects.create(slug=f"{name}-b", name=f"{name} board", layout=[cell(metric.key)])
    goal = {"id": "g", "metric": metric.key, "target": {"op": ">", "value": 1}}
    return [
        metric,
        Component.objects.create(key=f"{name}_c", name=f"{name} card", type="metric", metric=metric.key),
        board,
        GoalList.objects.create(slug=f"{name}-g", name=name, sections=[{"title": "All", "goals": [goal]}]),
        Report.objects.create(slug=f"{name}-r", name=name, items=[{"metric": metric.key}]),
        Playlist.objects.create(slug=f"{name}-p", name=name, items=[{"dashboard": board.slug}]),
    ]


def test_without_a_policy_nothing_is_hidden() -> None:
    viewer = user("blue-viewer")
    for row in rows("red"):
        assert row.can_view(viewer)
        assert type(row).objects.visible_to(viewer).filter(pk=row.pk).exists()
    assert user_may_read(get_def("t_red"), viewer)  # type: ignore[arg-type]


def test_a_policy_hides_every_kind_of_row(policy: None) -> None:
    red, blue, staff = user("red-viewer"), user("blue-viewer"), user("boss", is_staff=True)
    for row in rows("red"):
        assert row.scope == "red", row
        for person, sees in ((red, True), (blue, False), (staff, True)):
            assert row.can_view(person) is sees, (row, person)
            assert type(row).objects.visible_to(person).filter(pk=row.pk).exists() is sees, (row, person)
    assert user_may_read(get_def("t_red"), red)  # type: ignore[arg-type]
    assert not user_may_read(get_def("t_red"), blue)  # type: ignore[arg-type]


def test_a_blank_scope_is_everyones(policy: None) -> None:
    board = Dashboard.objects.create(slug="open", name="Open")
    assert board.scope == ""
    assert board.can_view(user("blue-viewer"))


def test_a_policy_that_raises_opens_nothing(policy: None) -> None:
    metric = rows("red")[0]
    viewer = user("red-viewer")

    def broken(_user: Any) -> None:
        raise RuntimeError("no")

    set_scope_policy(broken)
    assert scopes_for(viewer) == frozenset()
    assert not metric.can_view(viewer)
    assert not Metric.objects.visible_to(viewer).filter(pk=metric.pk).exists()


def test_a_row_cannot_mix_scopes(policy: None) -> None:
    rows("red"), rows("blue")
    with pytest.raises(ValidationError, match="more than one scope"):
        Dashboard(slug="mix", name="Mix", layout=[cell("red_m"), cell("blue_m", 3)]).full_clean()
    with working_in("blue"):
        empty = Dashboard.objects.create(slug="empty", name="Empty")
    assert empty.scope == "blue"
    empty.layout = [cell("red_m")]
    with pytest.raises(ValidationError, match="belongs to one scope"):
        empty.save(update_fields=["layout"])


def test_a_personal_row_takes_its_owners_scope(policy: None) -> None:
    owner, other = user("red-owner"), user("blue-viewer")
    board = Dashboard.objects.create(slug="mine", name="Mine", owner=owner, shared_with_everyone=True)
    assert board.scope == "red"
    assert board.can_view(user("red-viewer"))
    assert not board.can_view(other)


def test_sharing_by_name_stays_inside_the_scope(policy: None) -> None:
    owner, inside, outside = user("red-owner"), user("red-viewer"), user("blue-viewer")
    board = Dashboard.objects.create(slug="mine", name="Mine", owner=owner)
    set_sharing(board, actor=owner, add=[inside.username, outside.username])
    assert list(board.shared_with.all()) == [inside]
    assert not Notification.objects.filter(recipient=outside).exists()


def test_the_share_dialog_does_not_find_outsiders(policy: None, client: Any) -> None:
    owner, outside = user("red-owner"), user("blue-viewer")
    Dashboard.objects.create(slug="mine", name="Mine", owner=owner)
    client.force_login(owner)
    url = f"/smallstack/dashboards/d/mine/share/?q={outside.username}"
    html = client.get(url, headers={"HX-Request": "true"}).content.decode()
    assert f'value="{outside.username}"' not in html.replace(f'name="q" value="{outside.username}"', "")


def test_the_report_builder_offers_only_visible_metrics(policy: None) -> None:
    rows("red"), rows("blue")
    offered = {m["key"] for m in report_metric_choices(user("blue-viewer"), None)}
    assert "blue_m" in offered
    assert "red_m" not in offered


# --- An everyone's row that gets its first scoped data ----------------------


@pytest.mark.parametrize("partial", [True, False], ids=["update_fields", "full-save"])
def test_an_empty_board_takes_the_scope_of_its_first_card(policy: None, partial: bool) -> None:
    """Staff make a dashboard, then add cards: no working_in needed."""
    rows("red")
    board = Dashboard.objects.create(slug="new", name="New", created_by=user("boss", is_staff=True))
    assert board.scope == ""
    board.layout = [cell("red_m")]
    board.save(**({"update_fields": ["layout"]} if partial else {}))
    board.refresh_from_db()
    assert board.scope == "red"
    assert not board.can_view(user("blue-viewer"))
    assert board.can_view(user("red-viewer"))


def test_a_personal_board_cant_use_a_scope_its_owner_cant_see(policy: None) -> None:
    rows("red")
    set_scope_policy(lambda u: None if u.is_staff else frozenset(u.username.split("-")[:2]))
    owner = user("blue-green-owner")  # two scopes: a new board of theirs starts blank
    board = Dashboard.objects.create(slug="mine", name="Mine", owner=owner)
    assert board.scope == ""
    board.layout = [cell("red_m")]
    with pytest.raises(ValidationError, match="no metric with key 'red_m'"):
        board.save()
    board.refresh_from_db()
    assert board.scope == ""


def test_an_apps_default_or_a_system_board_stays_everyones(policy: None) -> None:
    rows("red")
    default = Dashboard.objects.create(slug="shipped", name="Shipped", provided_by="someapp")
    system = Dashboard.objects.create(slug="home", name="Home", system_key="home")
    for board in (default, system):
        board.layout = [cell("red_m")]
        with pytest.raises(ValidationError, match="Everyone can see this"):
            board.save(update_fields=["layout"])
        board.refresh_from_db()
        assert board.scope == ""


def test_a_board_an_everyones_playlist_shows_stays_everyones(policy: None) -> None:
    rows("red")
    board = Dashboard.objects.create(slug="open", name="Open")
    Playlist.objects.create(slug="wall", name="Wall", items=[{"dashboard": "open"}])
    board.layout = [cell("red_m")]
    with pytest.raises(ValidationError, match="Everyone can see this"):
        board.save()


def test_a_goal_list_an_everyones_board_shows_stays_everyones(policy: None) -> None:
    rows("red")
    goals = GoalList.objects.create(slug="open-goals", name="Open goals")
    card = {"id": "g", "type": "goals", "x": 0, "y": 0, "w": 6, "h": 4, "options": {"goal_list": "open-goals"}}
    Dashboard.objects.create(slug="open", name="Open", layout=[card])
    goals.sections = [{"title": "All", "goals": [{"id": "g", "metric": "red_m", "target": {"op": ">", "value": 1}}]}]
    with pytest.raises(ValidationError, match="Everyone can see this"):
        goals.save()


def test_a_metric_keeps_the_scope_it_was_made_with(policy: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A metric is defined by its source: pointing a blank one at a scoped
    dataset is refused, not a quiet move out of everyone's sight."""
    dfn = DatasetDef(key="t_open", fn=lambda: RequestLog.objects.all(), access="auth")
    monkeypatch.setitem(registry._dataset_registry, dfn.key, dfn)
    metric = Metric.objects.create(key="open_m", name="Open", dataset="t_open", agg="count")
    assert metric.scope == ""
    metric.dataset = "t_red"
    with pytest.raises(ValidationError, match="Everyone can see this"):
        metric.save()


# --- A refusal doesn't say what another scope has ---------------------------


def _refusal(make: Any, key: str) -> str:
    with pytest.raises(ValidationError) as caught:
        make(key).full_clean()
    return str(caught.value.message_dict).replace(key, "KEY")


@pytest.mark.parametrize(
    ("kind", "hidden", "missing"),
    [
        ("dashboard", "red_m", "nope_m"),
        ("metric", "t_red", "t_nope"),
        ("rate", "red_m", "nope_m"),
        ("card", "red_m", "nope_m"),
        ("goal list", "red_m", "nope_m"),
        ("report", "red_m", "nope_m"),
        ("playlist", "red-b", "nope-b"),
    ],
)
def test_another_scopes_key_is_refused_as_missing(policy: None, kind: str, hidden: str, missing: str) -> None:
    """Someone in blue naming red's metric, dataset or dashboard gets the
    answer a key that doesn't exist gets, word for word."""
    rows("red")
    me = user("blue-writer")
    mine = {"owner": me, "created_by": me}
    make = {
        "dashboard": lambda k: Dashboard(slug="b", name="B", layout=[cell(k)], **mine),
        "metric": lambda k: Metric(key="m", name="M", dataset=k, agg="count", **mine),
        "rate": lambda k: Metric(key="m", name="M", source="rate", numerator=k, denominator=k, **mine),
        "card": lambda k: Component(key="c", name="C", type="metric", metric=k, **mine),
        "goal list": lambda k: GoalList(
            slug="g", name="G", sections=[{"title": "A", "goals": [{"id": "g", "metric": k}]}], **mine
        ),
        "report": lambda k: Report(slug="r", name="R", items=[{"metric": k}], **mine),
        "playlist": lambda k: Playlist(slug="p", name="P", items=[{"dashboard": k}], **mine),
    }[kind]
    assert _refusal(make, hidden) == _refusal(make, missing)
