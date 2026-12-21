"""A card's menu downloads its data (Download data) and the rows behind its
numbers (Download rows), as CSV.

Download data reads the card's ``board_values`` entry, the values an agent
checks with ``dashboard_snapshot``, so the file and the snapshot agree.
"""

from __future__ import annotations

import csv
import io

import pytest
from django.contrib.auth import get_user_model

from apps.activity.models import RequestLog
from apps.dashboards import components
from apps.dashboards.components import ComponentType, register_component_type
from apps.dashboards.exports import card_table
from apps.dashboards.models import Dashboard, GoalList, Metric
from apps.dashboards.tests.support import own

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_requests"


@pytest.fixture
def staff(client):
    user = User.objects.create_user("ce-staff", password="x", is_staff=True)
    client.force_login(user)
    return user


@pytest.fixture
def board(staff):
    for method, n in (("GET", 3), ("POST", 2)):
        for _ in range(n):
            RequestLog.objects.create(path="/x", method=method, status_code=200, response_time_ms=5)
    Metric(key="ce_requests", name="Requests", dataset=DS, period_field="timestamp").save()
    goals = [{"title": "Traffic", "goals": [{"metric": "ce_requests", "target": {"op": ">=", "value": 1}}]}]
    GoalList(name="Weekly", slug="ce-goals", sections=goals).save()
    d = Dashboard(
        name="Ops",
        slug="ce-ops",
        default_period="last_7",
        layout=[
            {"id": "num", "type": "metric", "metric": "ce_requests", "title": "Total", "x": 0, "y": 0, "w": 3, "h": 2},
            {
                "id": "split",
                "type": "metric_group",
                **own("ce_requests"),
                "title": "By method",
                "options": {"dimension": "method"},
                "x": 3,
                "y": 0,
                "w": 4,
                "h": 3,
            },
            {"id": "note", "type": "text", "options": {"markdown": "hello"}, "x": 7, "y": 0, "w": 3, "h": 2},
            {"id": "gl", "type": "goals", "options": {"goal_list": "ce-goals"}, "x": 0, "y": 3, "w": 6, "h": 3},
        ],
    )
    d.save()
    return d


def _csv(response) -> list[list[str]]:
    assert response.status_code == 200, response.content
    assert response["Content-Type"].startswith("text/csv")
    return list(csv.reader(io.StringIO(response.content.decode())))


def _export(client, cell: str, period: str = "last_7"):
    return client.get(f"/smallstack/dashboards/d/ce-ops/cards/{cell}/export/?period={period}")


def test_the_menu_offers_downloads_where_the_card_has_data(client, staff, board):
    html = client.get("/smallstack/dashboards/d/ce-ops/").content.decode()
    assert 'data-card-action="export"' in html and 'data-card-action="export-rows"' in html
    assert 'data-export-url="/smallstack/dashboards/d/ce-ops/cards/num/export/?period=last_7"' in html
    assert 'data-export-url="/smallstack/dashboards/d/ce-ops/cards/split/export/?period=last_7"' in html
    # The rows behind a number, with the card's period; a note has neither download.
    assert 'data-rows-export-url="/smallstack/dashboards/d/ce-ops/cards/num/rows/?format=csv&amp;period=last_7"' in html
    assert "cards/note/export/" not in html and "cards/note/rows/" not in html


def test_a_number_downloads_as_one_row(client, staff, board):
    rows = _csv(_export(client, "num"))
    assert rows[0] == ["Value", "Shown as", "Unit", "State", "Period"]
    assert rows[1][0] == "5" and len(rows) == 2
    assert 'filename="total.csv"' in _export(client, "num")["Content-Disposition"]


def test_a_split_downloads_its_groups(client, staff, board):
    rows = _csv(_export(client, "split"))
    assert rows[0][:3] == ["method", "Value", "Shown as"]
    assert {(r[0], r[1]) for r in rows[1:]} >= {("GET", "3"), ("POST", "2")}


def test_the_download_follows_the_period(client, staff, board):
    RequestLog.objects.update(timestamp="2020-01-01T00:00:00Z")
    assert _csv(_export(client, "num"))[1][0] == "0"
    assert int(_csv(_export(client, "num", "all"))[1][0]) >= 5  # with this test's own requests, logged


def test_a_goal_list_downloads_its_goals(client, staff, board):
    rows = _csv(_export(client, "gl"))
    assert rows[0] == ["Section", "Goal", "Value", "Shown as", "Target", "Status"]
    assert rows[1][0] == "Traffic" and rows[1][2] == "5"


def test_a_note_has_no_data(client, staff, board):
    assert _export(client, "note").status_code == 404


def test_the_rows_download_is_the_rows_csv(client, staff, board):
    resp = client.get("/smallstack/dashboards/d/ce-ops/cards/num/rows/?format=csv&period=last_7")
    rows = _csv(resp)
    assert len(rows) == 1 + 5


def test_a_rows_download_cut_at_the_limit_says_so(client, staff, board, monkeypatch):
    """The rows CSV holds at most EXPORT_LIMIT rows; one cut there says so in its file
    name and an ``X-Rows-Truncated`` header, and one that isn't doesn't (main-review C1-7, T2-7)."""
    from apps.dashboards import metrics

    url = "/smallstack/dashboards/d/ce-ops/cards/num/rows/?format=csv&period=last_7"
    whole = client.get(url)
    assert "X-Rows-Truncated" not in whole and 'filename="ce_requests-rows.csv"' in whole["Content-Disposition"]
    monkeypatch.setattr(metrics, "EXPORT_LIMIT", 3)
    cut = client.get(url)
    assert len(_csv(cut)) == 1 + 3
    assert cut["X-Rows-Truncated"] == "3" and 'filename="ce_requests-rows-first-3.csv"' in cut["Content-Disposition"]


def test_someone_who_cant_open_the_dashboard_gets_nothing(client, board):
    stranger = User.objects.create_user("ce-stranger", password="x")
    owner = User.objects.create_user("ce-owner", password="x")
    Dashboard.objects.filter(pk=board.pk).update(owner=owner)  # someone else's personal dashboard
    client.force_login(stranger)
    assert _export(client, "num").status_code == 404


def test_a_card_type_of_your_own_downloads_its_list_of_objects(client, staff):
    register_component_type(
        ComponentType(
            key="t_export_events",
            label="Events",
            template="dashboards/cells/error.html",
            build=lambda c, x: {"message": "x"},
            values=lambda c, x: {
                "mode": "list",
                "events": [{"title": "Deploy", "day": "2026-12-01"}, {"title": "Audit"}],
            },
        )
    )
    try:
        Dashboard(name="E", slug="ce-ev", layout=[{"id": "e", "type": "t_export_events"}]).save()
        rows = _csv(client.get("/smallstack/dashboards/d/ce-ev/cards/e/export/"))
        assert rows == [["title", "day"], ["Deploy", "2026-12-01"], ["Audit", ""]]
    finally:
        components._TYPES.pop("t_export_events", None)


def test_card_table_shapes():
    assert card_table({"markdown": "x", "options": {}}) is None
    headers, rows = card_table({"type": "calendar", "calendars": ["tasks"], "total": 0, "events": []})
    assert headers[:2] == ["Calendar", "Title"] and rows == []  # an empty window still downloads
    headers, rows = card_table(
        {
            "series": [
                {"label": "Dec 1", "lo": "2026-12-01", "hi": "2026-12-08", "value": 4, "display": "4", "partial": True}
            ]
        }
    )
    assert headers[:3] == ["Period", "First day", "Last day"] and rows == [
        ["Dec 1", "2026-12-01", "2026-12-07", 4, "4", "yes"]
    ]
    headers, rows = card_table(
        {
            "dimension": "kind",
            "groups": [{"label": "a", "value": 1, "display": "1", "percent": 25.0}],
            "total": {"value": 4, "display": "4"},
        }
    )
    assert headers == ["kind", "Value", "Shown as", "Percent"] and rows[-1] == ["Total", 4, "4", None]
