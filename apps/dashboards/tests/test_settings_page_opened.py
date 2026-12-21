"""A settings page left open doesn't undo settings changed after it was opened
(Q1-1). The page sends back what it showed when it was opened (``opened``): a
field the person left alone keeps whatever is stored now, and one they changed
that someone else changed too is refused with the reload link. Real roads: the
settings page (GET, then POST what the browser would), REST and MCP."""

from __future__ import annotations

import json
from html.parser import HTMLParser

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


class _Form(HTMLParser):
    """The settings form's fields as a browser would post them."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self._select: str | None = None
        self._textarea: str | None = None
        self._in_form = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == "df-form":
            self._in_form = True
        if not self._in_form:
            return
        if tag == "input" and a.get("name") and a.get("type") not in ("file", "submit", "button"):
            if a.get("type") in ("checkbox", "radio"):
                if "checked" in a:
                    self.fields[a["name"]] = a.get("value", "on")
            else:
                self.fields[a["name"]] = a.get("value") or ""
        elif tag == "select":
            self._select = a.get("name")
            self.fields.setdefault(self._select or "", "")
        elif tag == "option" and self._select and "selected" in a:
            self.fields[self._select] = a.get("value") or ""
        elif tag == "textarea" and a.get("name"):
            self._textarea = a["name"]
            self.fields[self._textarea] = ""

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None
        elif tag == "form":
            self._in_form = False

    def handle_data(self, data):
        if self._textarea:
            self.fields[self._textarea] += data


@pytest.fixture
def staff():
    return User.objects.create_user("q11-staff", password="x", is_staff=True)


@pytest.fixture
def board():
    d = Dashboard(name="Q11", slug="q11", layout=[])
    d.save()
    return d


def _open(client, board):
    parser = _Form()
    parser.feed(client.get(f"/smallstack/dashboards/boards/{board.pk}/edit/").content.decode())
    assert "opened" in parser.fields, sorted(parser.fields)
    return dict(parser.fields)


def _save(client, board, fields, **change):
    return client.post(f"/smallstack/dashboards/boards/{board.pk}/edit/", {**fields, **change})


def test_two_pages_saved_in_turn_keep_both_changes(staff, board):
    a, b = Client(), Client()
    a.force_login(staff)
    b.force_login(staff)
    page_a, page_b = _open(a, board), _open(b, board)
    assert _save(a, board, page_a, name="Renamed by A").status_code in (200, 302)
    assert _save(b, board, page_b, description="Described by B").status_code in (200, 302)
    stored = Dashboard.objects.get(pk=board.pk)
    assert (stored.name, stored.description) == ("Renamed by A", "Described by B")


def test_a_stale_page_doesnt_undo_an_agent_making_the_board_personal(staff, board):
    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    raw = APIToken.create_token(user=staff, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"visibility": "personal", "name": "Agent named"}),
        "application/json",
    )
    assert resp.status_code == 200, resp.json()
    assert _save(page, board, opened, description="Page description").status_code in (200, 302)
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.owner == staff and stored.name == "Agent named" and stored.description == "Page description"


def test_the_same_field_changed_on_two_pages_is_refused_with_a_reload_link(staff, board):
    a, b = Client(), Client()
    a.force_login(staff)
    b.force_login(staff)
    page_a, page_b = _open(a, board), _open(b, board)
    _save(a, board, page_a, name="A's name")
    resp = _save(b, board, page_b, name="B's name")
    html = resp.content.decode()
    assert resp.status_code == 200 and "since you opened this page" in html and "Reload this page" in html
    assert Dashboard.objects.get(pk=board.pk).name == "A's name"


# -- Q2-1: `opened` checked strictly, and kept off the agent surfaces -----------------


@pytest.mark.parametrize("bad", [{"name": "x"}, ["a"], 5, "[" * 50000, '{"name": ["x"]}', '{"colour": "x"}'])
def test_rest_refuses_a_malformed_opened_with_a_400_never_a_500(staff, board, bad):
    raw = APIToken.create_token(user=staff, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"opened": bad, "description": "d"}),
        "application/json",
    )
    assert resp.status_code == 400 and "opened" in json.dumps(resp.json()), resp.content[:300]
    resp = rest.post(
        "/smallstack/api/dashboards/boards/", json.dumps({"name": "q2", "opened": bad}), "application/json"
    )
    assert resp.status_code == 400, resp.content[:300]


def test_the_settings_page_refuses_a_malformed_opened_as_a_form_error(staff, board):
    page = Client()
    page.force_login(staff)
    fields = _open(page, board)
    resp = _save(page, board, fields, opened="[" * 50000, name="x")
    assert resp.status_code == 200 and "opened:" in resp.content.decode()
    assert Dashboard.objects.get(pk=board.pk).name == "Q11"


def test_opened_isnt_offered_to_agents(staff, board, client):
    spec = client.get("/api/schema/openapi.json").json()
    assert "opened" not in spec["components"]["schemas"]["Dashboard"]["properties"]
    raw = APIToken.create_token(user=staff, name="t2", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    tools = {t["name"]: t for t in rest.post("/mcp", json.dumps(body), "application/json").json()["result"]["tools"]}
    assert "opened" not in tools["update_dashboard"]["inputSchema"]["properties"]
    assert "opened" not in tools["create_dashboard"]["inputSchema"]["properties"]
    args = {"slug": board.slug, "description": "d", "opened": {}}
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "update_dashboard", "arguments": args},
    }
    out = rest.post("/mcp", json.dumps(body), "application/json").json()
    assert "result" in out and out["result"]["isError"] is True  # refused as an unknown argument, not an internal error


# -- Q2-3: the audit record names only what this person changed --------------------


def test_the_audit_record_of_a_merged_save_lists_only_the_persons_change(staff, board):
    from django.contrib.admin.models import LogEntry

    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    raw = APIToken.create_token(user=staff, name="t3", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"description": "agent", "tags": "ops", "visibility": "personal"}),
        "application/json",
    )
    assert _save(page, board, opened, name="Person's name").status_code in (200, 302)
    entry = LogEntry.objects.filter(object_id=str(board.pk)).order_by("-id").first()
    assert entry is not None
    assert json.loads(entry.change_message) == [{"changed": {"fields": ["Name"]}}], entry.change_message


# -- Q2-5: the recheck under the row lock is what stops a same-field race ----------


def test_the_same_field_saved_meanwhile_is_refused_by_the_recheck_inside_the_save(staff, board, monkeypatch):
    from apps.dashboards import forms as dashboard_forms

    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    original = dashboard_forms.DashboardForm.clean

    def clean(self):
        cleaned = original(self)  # the page's early check passes: nothing moved yet
        Dashboard.objects.filter(pk=board.pk).update(name="Saved meanwhile")  # a second page's save lands
        return cleaned

    monkeypatch.setattr(dashboard_forms.DashboardForm, "clean", clean)
    resp = _save(page, board, opened, name="Mine")
    html = resp.content.decode()
    assert resp.status_code == 200 and "since you opened this page" in html and "Reload this page" in html
    assert Dashboard.objects.get(pk=board.pk).name == "Saved meanwhile"


# -- Q2-6: the message names fields as the page does; the same choice isn't a conflict --


def test_a_conflict_names_the_fields_label_and_the_same_choice_isnt_one(staff, board):
    a, b = Client(), Client()
    a.force_login(staff)
    b.force_login(staff)
    page_a, page_b = _open(a, board), _open(b, board)
    _save(a, board, page_a, default_period="mtd")
    html = _save(b, board, page_b, default_period="last_7").content.decode()
    error = html[html.index("since you opened this page") - 120 : html.index("since you opened this page")]
    assert "default period" in error and "default_period" not in error
    page_c, page_d = _open(a, board), _open(b, board)
    assert _save(a, board, page_c, visibility="personal").status_code in (200, 302)
    resp = _save(b, board, page_d, visibility="personal")  # the same choice: not a conflict
    assert "since you opened this page" not in resp.content.decode()
    assert Dashboard.objects.get(pk=board.pk).owner == staff


def test_an_untouched_multi_line_description_is_never_written(staff, board, monkeypatch):
    # Q3-1: a rename-only save posted the untouched description back (as a browser
    # does, with CRLF) and wrote it, undoing an agent's change made meanwhile.
    from apps.dashboards import forms as dashboard_forms

    Dashboard.objects.filter(pk=board.pk).update(description="line one\nline two")
    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    opened["description"] = "line one\r\nline two"  # what a browser posts
    original = dashboard_forms.DashboardForm.clean

    def clean(self):
        cleaned = original(self)
        Dashboard.objects.filter(pk=board.pk).update(description="the agent's text")  # lands now
        return cleaned

    monkeypatch.setattr(dashboard_forms.DashboardForm, "clean", clean)
    assert _save(page, board, opened, name="Renamed").status_code in (200, 302)
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.name == "Renamed" and stored.description == "the agent's text"


def test_conflicts_use_the_pages_labels(staff, board):
    a, b = Client(), Client()
    a.force_login(staff)
    b.force_login(staff)
    page_a, page_b = _open(a, board), _open(b, board)
    _save(a, board, page_a, refresh_seconds="60")
    html = _save(b, board, page_b, refresh_seconds="120").content.decode()
    error = html[html.index("since you opened this page") - 120 : html.index("since you opened this page")]
    assert "refresh every (seconds)" in error and "refresh seconds" not in error


# -- Q4-1: sharing from the settings page still checks the layout ---------------------


def test_a_board_showing_a_personal_metric_cant_be_shared_from_any_road(staff):
    from apps.dashboards.models import Metric

    mine = Metric(key="q41-mine", name="My private count", dataset="smallstack_requests", agg="count", owner=staff)
    mine.save()
    card = {"id": "m1", "type": "metric", "metric": "q41-mine", "x": 0, "y": 0, "w": 3, "h": 2}
    board = Dashboard(name="Mine", slug="q41", owner=staff, layout=[card])
    board.save()
    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    resp = _save(page, board, opened, visibility="shared")
    assert resp.status_code == 200, resp.status_code  # the form again, not a redirect and not a 500
    assert "personal" in resp.content.decode() and Dashboard.objects.get(pk=board.pk).owner == staff
    raw = APIToken.create_token(user=staff, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/", json.dumps({"visibility": "shared"}), "application/json"
    )
    assert resp.status_code == 400
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "update_dashboard", "arguments": {"slug": "q41", "visibility": "shared"}},
    }
    out = rest.post("/mcp", json.dumps(body), "application/json").json()
    assert out["result"]["isError"] is True
    assert Dashboard.objects.get(pk=board.pk).owner == staff  # personal on every road


def test_two_saves_validated_at_once_cant_both_win(staff, board):
    """T3-2: two saves of the same field from one opened page, interleaved so that
    both are validated (each sees the row as opened) before either writes. The
    second write is refused under the row lock, never a silent last-write-wins."""
    from apps.dashboards.forms import DashboardForm
    from apps.smallstack.exceptions import Conflict

    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    forms = []
    for who in ("A", "B"):
        data = {k: v for k, v in opened.items() if k != "csrfmiddlewaretoken"}
        data["description"] = f"Described by {who}"
        form = DashboardForm(data, instance=Dashboard.objects.get(pk=board.pk), user=staff)
        assert form.is_valid(), form.errors
        forms.append(form)
    forms[0].save()
    with pytest.raises(Conflict):
        forms[1].save()
    assert Dashboard.objects.get(pk=board.pk).description == "Described by A"


@pytest.mark.parametrize(
    "layout", ["not json", json.dumps([{"id": "b", "type": "text", "x": 0, "y": 0, "w": 4, "h": 2}])]
)
def test_a_settings_post_with_a_bad_layout_says_why(staff, board, layout):
    """Z1-2: a hand-built settings post carrying a layout the board refuses came
    back as the form with no word of why (the layout errors were shown only on
    create), and nothing was saved."""
    page = Client()
    page.force_login(staff)
    opened = _open(page, board)
    resp = _save(page, board, opened, layout=layout, description="Mine")
    html = resp.content.decode()
    assert resp.status_code == 200 and 'id="id_layout_error"' in html
    assert "The layout sent with this save can't be saved as it is" in html
    assert Dashboard.objects.get(pk=board.pk).description == ""


@pytest.mark.parametrize("kind", ["goal list", "report"])
def test_a_goal_list_or_report_conflict_names_it_and_shows_the_shared_reload_link(staff, kind):
    """G4-5: the opened-merge pages said "this dashboard's name" on a goal list and
    a report, with the link on its own line before the sentence. An agent renames
    it over /mcp while the page is open; the page's rename is refused."""
    from apps.dashboards.models import GoalList, Report
    from apps.smallstack.tests.agent_client import Agent

    staff.is_superuser = True
    staff.save()
    model, url_base, tool = (GoalList, "goals", "update_goal_list") if kind == "goal list" else (
        Report,
        "reports",
        "update_report",
    )
    row = model.objects.create(name="G45", slug="g45", created_by=staff)
    page = Client()
    page.force_login(staff)
    url = f"/smallstack/dashboards/{url_base}/{row.pk}/edit/"
    parser = _Form()
    html = page.get(url).content.decode()
    parser.feed(html.replace('id="glf-form"', 'id="df-form"').replace('id="rf-form"', 'id="df-form"'))
    fields = dict(parser.fields)
    Agent(staff).tool(tool, {"id": row.pk, "name": "Agent named"})
    resp = page.post(url, {**fields, "name": "Page named"})
    html = resp.content.decode()
    assert resp.status_code == 200 and f"Someone changed this {kind}&#x27;s name" in html, html[:200]
    sentence = html.index(f"Someone changed this {kind}")
    assert html.index('class="stale-version-reload"', sentence) > sentence  # the way on comes after the sentence
    row.refresh_from_db()
    assert row.name == "Agent named"
