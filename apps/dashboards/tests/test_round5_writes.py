"""Reports, goal lists and saved cards get what dashboards got (Q3-5, Q4-2):
every write saves only the columns it changed, the metric-delete cascade and
add_goal write only items / sections from the row as stored under the lock, and
an edit page (report, goal list, saved card and its Edit dialog) keeps the stored
value of every field the person didn't touch and refuses a same-field clash.
The other writer lands between the form's checks and its save, deterministically
(the live races are in the round's notes)."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards import forms as dashboard_forms
from apps.dashboards.models import Component, Dashboard, GoalList, Metric, Report, detach_metric
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


class _Form(HTMLParser):
    """A form's fields as a browser would post them."""

    def __init__(self, form_id: str) -> None:
        super().__init__()
        self.form_id = form_id
        self.fields: dict[str, list[str]] = {}
        self._select: str | None = None
        self._textarea: str | None = None
        self._in = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == self.form_id:
            self._in = True
        if not self._in:
            return
        name = a.get("name")
        if tag == "input" and name and a.get("type") not in ("file", "submit", "button"):
            if a.get("type") in ("checkbox", "radio"):
                if "checked" in a:
                    self.fields.setdefault(name, []).append(a.get("value", "on"))
            else:
                self.fields[name] = [a.get("value") or ""]
        elif tag == "select":
            self._select = name
            self.fields.setdefault(name or "", [])
        elif tag == "option" and self._select and "selected" in a:
            self.fields[self._select].append(a.get("value") or "")
        elif tag == "textarea" and name:
            self._textarea = name
            self.fields[name] = [""]

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None
        elif tag == "form":
            self._in = False

    def handle_data(self, data):
        if self._textarea:
            self.fields[self._textarea][0] += data


@pytest.fixture
def staff():
    return User.objects.create_user("r5-staff", password="x", is_staff=True, is_superuser=True)


@pytest.fixture
def page(staff):
    client = Client()
    client.force_login(staff)
    return client


@pytest.fixture
def rest(staff):
    raw = APIToken.create_token(user=staff, name="r5", access_level="staff")[1]
    return Client(headers={"authorization": f"Bearer {raw}"})


def _opened(page, url, form_id):
    parser = _Form(form_id)
    parser.feed(page.get(url).content.decode())
    assert "opened" in parser.fields, sorted(parser.fields)
    return parser.fields


def _post(page, url, fields, **change):
    data = {k: v for k, v in fields.items()}
    for k, v in change.items():
        data[k] = [v]
    return page.post(url, data)


def _meanwhile(monkeypatch, form_class, action):
    original = form_class.clean
    done = {"once": False}

    def clean(self):
        cleaned = original(self)
        if not done["once"]:
            done["once"] = True
            action()
        return cleaned

    monkeypatch.setattr(form_class, "clean", clean)


@pytest.fixture
def metric():
    m = Metric(key="r5-m", name="R5", dataset="smallstack_requests", agg="count")
    m.save()
    return m


# -- Q3-5: reports ----------------------------------------------------------------


def test_a_report_renamed_while_its_metric_is_deleted_doesnt_get_the_row_back(rest, staff, metric, monkeypatch):
    other = Metric(key="r5-keep", name="Keep", dataset="smallstack_requests", agg="count")
    other.save()
    report = Report(name="R5 report", slug="r5-report", items=[{"metric": "r5-m"}, {"metric": "r5-keep"}])
    report.save()

    def delete_the_metric():
        detach_metric(Metric.objects.get(key="r5-m"), staff)
        Metric.objects.filter(key="r5-m").delete()

    _meanwhile(monkeypatch, dashboard_forms.ReportForm, delete_the_metric)
    resp = rest.patch(
        f"/smallstack/api/dashboards/reports/{report.pk}/", json.dumps({"name": "Renamed"}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    stored = Report.objects.get(pk=report.pk)
    assert stored.name == "Renamed" and stored.items == [{"metric": "r5-keep"}]


def test_a_report_page_left_open_keeps_an_agents_rename(page, rest, metric):
    report = Report(name="R5 report", slug="r5-open", items=[{"metric": "r5-m"}])
    report.save()
    url = f"/smallstack/dashboards/reports/{report.pk}/edit/"
    fields = _opened(page, url, "rf-form")
    rest.patch(
        f"/smallstack/api/dashboards/reports/{report.pk}/", json.dumps({"name": "Agent named"}), "application/json"
    )
    assert _post(page, url, fields, description="from the page").status_code in (200, 302)
    stored = Report.objects.get(pk=report.pk)
    assert (stored.name, stored.description) == ("Agent named", "from the page")


# -- Q3-5: goal lists ---------------------------------------------------------------


def test_a_goal_list_renamed_while_a_goal_is_added_keeps_the_goal(rest, metric, monkeypatch):
    from apps.dashboards.goals import add_goal

    goals = GoalList(name="R5 goals", slug="r5-goals", sections=[{"title": "S", "goals": []}])
    goals.save()

    def add():
        add_goal(GoalList.objects.get(pk=goals.pk), {"metric": "r5-m", "target": {"op": ">=", "value": 1}}, "S")

    _meanwhile(monkeypatch, dashboard_forms.GoalListForm, add)
    resp = rest.patch(
        f"/smallstack/api/dashboards/goals/{goals.pk}/", json.dumps({"name": "Renamed"}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    stored = GoalList.objects.get(pk=goals.pk)
    assert stored.name == "Renamed" and len(stored.goals()) == 1


def test_a_goal_list_renamed_while_its_metric_is_deleted_doesnt_get_the_goal_back(rest, staff, metric, monkeypatch):
    """Evaluation 55 round 2 (Q3-5 carried): the report race's twin on a goal
    list. The metric is deleted over REST between the rename's checks and its
    save: the rename stands and the deleted metric's goal stays gone."""
    other = Metric(key="r5-keep-g", name="Keep", dataset="smallstack_requests", agg="count")
    other.save()
    goals = GoalList(
        name="R5 goals",
        slug="r5-goals-del",
        sections=[
            {
                "title": "S",
                "goals": [
                    {"id": "g1", "metric": "r5-m", "target": {"op": ">=", "value": 1}},
                    {"id": "g2", "metric": "r5-keep-g", "target": {"op": ">=", "value": 1}},
                ],
            }
        ],
    )
    goals.save()

    def delete_the_metric():
        resp = rest.delete(f"/smallstack/api/dashboards/metrics/{Metric.objects.get(key='r5-m').pk}/")
        assert resp.status_code in (200, 204), resp.content

    _meanwhile(monkeypatch, dashboard_forms.GoalListForm, delete_the_metric)
    resp = rest.patch(
        f"/smallstack/api/dashboards/goals/{goals.pk}/", json.dumps({"name": "Renamed"}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    stored = GoalList.objects.get(pk=goals.pk)
    assert not Metric.objects.filter(key="r5-m").exists()
    assert stored.name == "Renamed" and [g["metric"] for g in stored.goals()] == ["r5-keep-g"]


def test_a_goal_list_page_left_open_keeps_an_agents_goal(page, metric):
    from apps.dashboards.goals import add_goal

    goals = GoalList(name="R5 goals", slug="r5-goals-open", sections=[{"title": "S", "goals": []}])
    goals.save()
    url = f"/smallstack/dashboards/goals/{goals.pk}/edit/"
    fields = _opened(page, url, "glf-form")
    add_goal(GoalList.objects.get(pk=goals.pk), {"metric": "r5-m", "target": {"op": ">=", "value": 1}}, "S")
    assert _post(page, url, fields, name="Renamed on the page").status_code in (200, 302)
    stored = GoalList.objects.get(pk=goals.pk)
    assert stored.name == "Renamed on the page" and len(stored.goals()) == 1


# -- Q4-2: saved cards --------------------------------------------------------------


@pytest.fixture
def card():
    c = Component(key="r5-card", name="R5 card", type="text", description="first", tags="a", options={"markdown": "x"})
    c.save()
    return c


def test_a_saved_cards_edit_page_keeps_an_agents_description_and_tags(page, rest, card):
    url = f"/smallstack/dashboards/components/{card.pk}/edit/"
    fields = _opened(page, url, "cb-form")
    rest.patch(
        f"/smallstack/api/dashboards/components/{card.pk}/",
        json.dumps({"description": "agent's", "tags": "ops"}),
        "application/json",
    )
    assert _post(page, url, fields, name="Renamed card").status_code in (200, 302)
    stored = Component.objects.get(pk=card.pk)
    assert (stored.name, stored.description, stored.tags) == ("Renamed card", "agent's", "ops")


def test_the_edit_card_dialog_of_a_saved_card_keeps_an_agents_description(page, rest, card):
    board = Dashboard(
        name="R5", slug="r5-board", layout=[{"id": "k1", "component": "r5-card", "x": 0, "y": 0, "w": 3, "h": 2}]
    )
    board.save()
    url = "/smallstack/dashboards/d/r5-board/cards/k1/edit/"
    fields = _opened(page, url, "cb-form")
    rest.patch(
        f"/smallstack/api/dashboards/components/{card.pk}/", json.dumps({"description": "agent's"}), "application/json"
    )
    resp = _post(page, url, fields, name="Renamed in the dialog")
    assert resp.status_code == 200, resp.content.decode()[:300]
    stored = Component.objects.get(pk=card.pk)
    assert (stored.name, stored.description) == ("Renamed in the dialog", "agent's")


def test_a_same_field_clash_on_the_saved_card_page_is_refused_with_a_reload_link(page, rest, card):
    url = f"/smallstack/dashboards/components/{card.pk}/edit/"
    fields = _opened(page, url, "cb-form")
    rest.patch(
        f"/smallstack/api/dashboards/components/{card.pk}/", json.dumps({"description": "agent's"}), "application/json"
    )
    html = _post(page, url, fields, description="mine").content.decode()
    assert re.search(r"since you opened this page", html) and "Reload this page" in html
    assert Component.objects.get(pk=card.pk).description == "agent's"
