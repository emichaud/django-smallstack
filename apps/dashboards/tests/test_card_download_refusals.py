"""A card's downloads, for a viewer who may open the dashboard but not read the card.

The menu offers neither download, and each route refuses the same way: 403,
without the card's design (a table's drill-down columns used to ride out in a
redirect's ``Location``, and an info card on a staff-only card type offered a
download that then answered 403). Main-review C1-3 (T2-1), C1-4 (T2-2, T2-8).
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.models import Dashboard
from apps.smallstack import dashboard as widget_registry
from apps.smallstack.displays import DashboardWidget

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_requests"  # staff tier


class OpenRowsWidget(DashboardWidget):
    """No gate of its own: only the info card type (staff only) keeps a member out."""

    title = "Open rows"

    def get_data(self, model_class=None):
        return {"headline": "x"}

    def get_rows(self, model_class=None, user=None):
        return [{"n": 1}]


@pytest.fixture
def board(monkeypatch):
    widget = OpenRowsWidget()
    monkeypatch.setattr(widget_registry, "_standalone_widgets", [widget])
    key = f"{type(widget).__module__}.{type(widget).__qualname__}"
    d = Dashboard(
        name="Shared",
        slug="dr-shared",
        layout=[
            {"id": "wr", "type": "widget", "options": {"widget": key}, "x": 0, "y": 0, "w": 3, "h": 2},
            {"id": "num", "type": "metric", "dataset": DS, "agg": "count", "x": 3, "y": 0, "w": 3, "h": 2},
            {
                "id": "tbd",
                "type": "table",
                "dataset": DS,
                "agg": "count",
                "options": {"drilldown": {"columns": ["path", "method"]}},
                "x": 0,
                "y": 2,
                "w": 6,
                "h": 3,
            },
        ],
    )
    d.save()
    return d


@pytest.fixture
def member(client):
    user = User.objects.create_user("dr-member", password="x")
    client.force_login(user)
    return user


def test_the_menu_offers_no_download_for_a_card_the_viewer_cant_read(client, member, board):
    html = client.get("/smallstack/dashboards/d/dr-shared/").content.decode()
    assert "data-export-url=" not in html.replace('data-export-url=""', "")
    assert "cards/wr/export/" not in html and "cards/tbd/rows/" not in html


@pytest.mark.parametrize(
    "url",
    [
        "cards/wr/export/",  # an info card on a staff-only card type
        "cards/num/export/",  # Download data
        "cards/num/rows/?format=csv",  # Download rows
        "cards/tbd/export/",  # a table's Download data (its rows)
        "cards/tbd/rows/?format=csv",
    ],
)
def test_every_refused_download_is_a_403_without_the_cards_design(client, member, board, url):
    resp = client.get(f"/smallstack/dashboards/d/dr-shared/{url}")
    assert resp.status_code == 403
    assert "Location" not in resp and b"drill" not in resp.content


def test_staff_still_download_them(client, board):
    client.force_login(User.objects.create_user("dr-staff", password="x", is_staff=True))
    assert client.get("/smallstack/dashboards/d/dr-shared/cards/wr/export/").status_code == 200
    assert client.get("/smallstack/dashboards/d/dr-shared/cards/num/rows/?format=csv").status_code == 200
    table = client.get("/smallstack/dashboards/d/dr-shared/cards/tbd/export/")
    assert table.status_code == 302 and "drill=" in table["Location"]
