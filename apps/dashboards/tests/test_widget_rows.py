"""An info card downloads its widget's rows (``DashboardWidget.get_rows``).

A widget hands the card finished HTML, so the card had no table to export. A
widget that also supplies rows gets **Download data** on its card, and its
headline and rows in ``dashboard_snapshot``; one that doesn't keeps no download.
"""

from __future__ import annotations

import csv
import io

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.boards import board_values
from apps.dashboards.models import Dashboard
from apps.smallstack import dashboard as widget_registry
from apps.smallstack.displays import DashboardWidget, widget_has_rows, widget_rows

pytestmark = pytest.mark.django_db

User = get_user_model()


class LeadersWidget(DashboardWidget):
    title = "Top passing TDs"

    def get_data(self, model_class=None):
        return {"headline": "Goff 31", "detail": "league leader"}

    def get_rows(self, model_class=None, user=None):
        self.asked_for = user
        return [
            {"Rank": 1, "Player": "Jared Goff", "Team": "DET", "TDs": 31},
            {"Rank": 2, "Player": "Joe Burrow", "Team": "CIN", "TDs": 29},
        ]


class StatusWidget(DashboardWidget):
    title = "Status"

    def get_data(self, model_class=None):
        return {"headline": "All good", "detail": "3 checks"}


class HiddenWidget(LeadersWidget):
    title = "Hidden"

    def visible_to(self, user):
        return False


class BrokenRowsWidget(StatusWidget):
    def get_rows(self, model_class=None):
        return "not a list"


def _key(widget: DashboardWidget) -> str:
    return f"{type(widget).__module__}.{type(widget).__qualname__}"


@pytest.fixture
def widgets(monkeypatch):
    found = [LeadersWidget(), StatusWidget(), HiddenWidget(), BrokenRowsWidget()]
    monkeypatch.setattr(widget_registry, "_standalone_widgets", list(found))
    return {type(w).__name__: w for w in found}


@pytest.fixture
def staff(client):
    user = User.objects.create_user("wr-staff", password="x", is_staff=True)
    client.force_login(user)
    return user


@pytest.fixture
def board(widgets):
    layout = [
        {"id": name.lower(), "type": "widget", "options": {"widget": _key(w)}, "x": 3 * n, "y": 0, "w": 3, "h": 2}
        for n, (name, w) in enumerate(widgets.items())
    ]
    d = Dashboard(name="Leaders", slug="wr-leaders", layout=layout)
    d.save()
    return d


def test_only_a_widget_that_overrides_get_rows_has_rows(widgets):
    assert widget_has_rows(widgets["LeadersWidget"]) and not widget_has_rows(widgets["StatusWidget"])
    assert widget_rows(widgets["StatusWidget"]) is None
    with pytest.raises(TypeError, match="list of dicts"):
        widget_rows(widgets["BrokenRowsWidget"])


def test_the_menu_offers_download_data_only_for_a_widget_with_rows(client, staff, board):
    html = client.get("/smallstack/dashboards/d/wr-leaders/").content.decode()
    assert 'data-export-url="/smallstack/dashboards/d/wr-leaders/cards/leaderswidget/export/' in html
    assert "cards/statuswidget/export/" not in html
    assert "cards/hiddenwidget/export/" not in html  # nor for a widget this viewer can't see
    assert "cards/leaderswidget/rows/" not in html  # a widget has no drill-down rows


def test_download_data_is_the_widgets_rows_in_order(client, staff, board, widgets):
    resp = client.get("/smallstack/dashboards/d/wr-leaders/cards/leaderswidget/export/")
    assert resp.status_code == 200 and resp["Content-Type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(resp.content.decode())))
    assert rows == [
        ["Rank", "Player", "Team", "TDs"],
        ["1", "Jared Goff", "DET", "31"],
        ["2", "Joe Burrow", "CIN", "29"],
    ]
    assert widgets["LeadersWidget"].asked_for == staff  # told who's viewing, to return only theirs


def test_a_widget_without_rows_or_out_of_sight_downloads_nothing(client, staff, board):
    assert client.get("/smallstack/dashboards/d/wr-leaders/cards/statuswidget/export/").status_code == 404
    assert client.get("/smallstack/dashboards/d/wr-leaders/cards/hiddenwidget/export/").status_code == 403
    assert client.get("/smallstack/dashboards/d/wr-leaders/cards/brokenrowswidget/export/").status_code == 400


def test_the_snapshot_carries_the_widgets_headline_and_rows(rf, staff, board):
    request = rf.get("/")
    request.user = staff
    entries = {e["id"]: e for e in board_values(board, request, None)}
    leaders = entries["leaderswidget"]
    assert leaders["headline"] == "Goff 31" and leaders["detail"] == "league leader"
    assert leaders["rows"][0] == {"Rank": 1, "Player": "Jared Goff", "Team": "DET", "TDs": 31}
    assert entries["statuswidget"]["headline"] == "All good" and "rows" not in entries["statuswidget"]
    assert entries["hiddenwidget"].get("restricted") is True and "rows" not in entries["hiddenwidget"]
    assert entries["brokenrowswidget"]["error"] == "This widget failed to load."
