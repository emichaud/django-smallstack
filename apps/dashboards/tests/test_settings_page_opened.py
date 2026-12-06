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
