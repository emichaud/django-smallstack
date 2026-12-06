"""The dashboard settings page against a layout write made while it saves
(Y1-1 / Y1-2). The page has no layout field, so it must not write the layout
at all; a hand-built POST that does send a layout with a version that loses the
race gets the form back with a reload link, never a 500. The interleave is made
deterministic: the other writer commits between the form's checks and its save,
the window two concurrent requests hit (the gate's race2.py / race3.py)."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards import forms as dashboard_forms
from apps.dashboards.boards import layout_version
from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

User = get_user_model()


def _note(cid, x, text):
    return {"id": cid, "type": "text", "options": {"markdown": text}, "x": x, "y": 0, "w": 3, "h": 2}


@pytest.fixture
def board():
    d = Dashboard(name="Settings", slug="y1-settings", layout=[_note("c1", 0, "one"), _note("c2", 3, "two")])
    d.save()
    return d


@pytest.fixture
def page():
    staff = User.objects.create_user("y1-staff", password="x", is_staff=True)
    client = Client()
    client.force_login(staff)
    return client


@pytest.fixture
def agent_writes_meanwhile(monkeypatch):
    """Between the form's validation and its save, an agent's layout write lands."""
    original = dashboard_forms.DashboardForm.clean

    def clean(self):
        cleaned = original(self)
        stored = Dashboard.objects.get(slug="y1-settings")
        stored.layout = [{**c, "title": "AGENT"} if c["id"] == "c2" else c for c in stored.layout]
        stored.save()
        return cleaned

    monkeypatch.setattr(dashboard_forms.DashboardForm, "clean", clean)


def _settings_post(board, **extra):
    data = {
        "name": "Renamed",
        "slug": board.slug,
        "description": "",
        "cover_alt": "",
        "default_period": "",
        "refresh_seconds": "",
        "visibility": "shared",
        "tags": "",
        "version": layout_version(board.layout),
    }
    return {**data, **extra}


def test_the_settings_page_carries_the_version(page, board):
    html = page.get(f"/smallstack/dashboards/boards/{board.pk}/edit/").content.decode()
    assert f'value="{layout_version(board.layout)}"' in html and 'name="version"' in html


def test_a_settings_save_never_undoes_a_layout_write_made_meanwhile(page, board, agent_writes_meanwhile):
    resp = page.post(f"/smallstack/dashboards/boards/{board.pk}/edit/", _settings_post(board))
    assert resp.status_code in (200, 302), resp.content.decode()[:300]
    stored = Dashboard.objects.get(slug="y1-settings")
    assert stored.name == "Renamed"
    assert stored.cell("c2")["title"] == "AGENT"  # the agent's layout write is kept


def test_a_hand_built_post_with_a_losing_version_gets_the_form_back_not_a_500(page, board, agent_writes_meanwhile):
    layout = [{**c, "title": "MINE"} if c["id"] == "c1" else c for c in board.layout]
    resp = page.post(
        f"/smallstack/dashboards/boards/{board.pk}/edit/", _settings_post(board, layout=json.dumps(layout))
    )
    html = resp.content.decode()
    assert resp.status_code == 200 and "changed since you read it" in html and "Reload this page" in html
    stored = Dashboard.objects.get(slug="y1-settings")
    assert stored.cell("c2")["title"] == "AGENT" and "title" not in stored.cell("c1")


# -- Z1-1: a layout write at the same moment as a settings save ----------------------


@pytest.fixture
def settings_save_meanwhile(monkeypatch):
    """Between a layout write's checks and its save, a settings save lands: the
    board renamed and made personal (as Z1's race_vis2.py did at once)."""
    original = dashboard_forms.DashboardForm.clean
    done = {"once": False}

    def clean(self):
        cleaned = original(self)
        if "layout" in self.fields and not done["once"]:
            done["once"] = True
            owner = User.objects.get(username="y1-staff")
            Dashboard.objects.filter(slug="y1-settings").update(name="Made personal", owner=owner)
        return cleaned

    monkeypatch.setattr(dashboard_forms.DashboardForm, "clean", clean)


def test_a_layout_write_never_undoes_a_settings_change_made_meanwhile(page, board, settings_save_meanwhile):
    from apps.smallstack.models import APIToken

    staff = User.objects.get(username="y1-staff")
    raw = APIToken.create_token(user=staff, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    read = rest.get(f"/smallstack/api/dashboards/boards/{board.pk}/").json()
    layout = [{**c, "title": "AGENT"} if c["id"] == "c2" else c for c in read["layout"]]
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"layout": layout, "version": read["version"]}),
        "application/json",
    )
    assert resp.status_code == 200, resp.json()
    stored = Dashboard.objects.get(slug="y1-settings")
    assert stored.cell("c2")["title"] == "AGENT"  # the layout write landed
    assert stored.name == "Made personal" and stored.owner == staff  # and didn't put the settings back


# -- Z1-2: a crafted settings POST with a stale version says so ------------------------


def test_a_stale_version_on_the_settings_page_shows_the_error(page, board):
    stale = layout_version(board.layout)
    Dashboard.objects.filter(pk=board.pk).update(layout=[_note("c9", 0, "agent")])
    layout = [_note("c1", 0, "mine")]
    resp = page.post(
        f"/smallstack/dashboards/boards/{board.pk}/edit/",
        _settings_post(board, layout=json.dumps(layout), version=stale),
    )
    html = resp.content.decode()
    assert resp.status_code == 200 and "changed since you read it" in html and "Reload this page" in html
    assert [c["id"] for c in Dashboard.objects.get(pk=board.pk).layout] == ["c9"]
