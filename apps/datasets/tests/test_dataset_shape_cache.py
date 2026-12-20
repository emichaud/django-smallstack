"""What a dataset *is* is read once; its rows are read fresh every time.

Every schema question (the model, the columns, a column's label or type) used to
call the dataset's function again: 35 calls for one number card, 169 for a
31-card dashboard page, 870 for a goal list of 15. A function that builds a
heavy query (many annotated columns) made a dashboard card take seconds and a
goal page tens of seconds. The shape is now kept on the dataset's definition
(``Dataset._shape``); rows still come from a fresh call, so new rows and a
function's own "now" are never frozen.
"""

from __future__ import annotations

import collections
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.activity.models import RequestLog
from apps.dashboards.models import Dashboard, GoalList, Metric
from apps.dashboards.tests.support import own
from apps.datasets import registry
from apps.datasets.core import Dataset
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db

CALLS: collections.Counter[str] = collections.Counter()


@pytest.fixture
def counted(monkeypatch):
    monkeypatch.setattr(registry, "_dataset_registry", dict(registry._dataset_registry))
    CALLS.clear()

    @dataset("t_counted", columns=["method", "status_code", "timestamp", "response_time_ms"], access="auth")
    def _ds(request=None):
        CALLS["fn"] += 1
        # A filter with its own "now", as real datasets have: it must move with time.
        return RequestLog.objects.filter(timestamp__gte=timezone.now() - timedelta(days=30))

    return Dataset(registry._dataset_registry["t_counted"])


@pytest.fixture
def staff(client):
    client.force_login(get_user_model().objects.create_user("sc-staff", password="x", is_staff=True))


def _log(n: int) -> None:
    for _ in range(n):
        RequestLog.objects.create(path="/x", method="GET", status_code=200, response_time_ms=5)


def test_schema_questions_build_the_query_once(counted):
    counted.columns()
    CALLS.clear()
    for _ in range(5):
        counted.model
        counted.columns()
        counted.column_names()
        counted.filter_column_types()
        counted.column_label("method")
    assert CALLS["fn"] == 0
    # schema() still reads rows for its dropdowns' values; only its shape is kept.
    CALLS.clear()
    counted.schema()
    first = CALLS["fn"]
    CALLS.clear()
    counted.schema()
    assert CALLS["fn"] == first


def test_rows_are_read_fresh_every_time(counted):
    _log(2)
    assert counted.scalar(agg="count") == 2
    _log(1)
    assert counted.scalar(agg="count") == 3  # not a cached queryset's cached rows
    _log(1)
    RequestLog.objects.filter(pk=RequestLog.objects.order_by("-pk").first().pk).update(
        timestamp=timezone.now() - timedelta(days=40)
    )
    assert counted.scalar(agg="count") == 3  # the function's own window still applies


def test_a_fresh_registry_builds_its_own_shape(counted, monkeypatch):
    counted.columns()
    monkeypatch.setattr(registry, "_dataset_registry", {})

    @dataset("t_counted", columns=["path"])
    def _again(request=None):
        return RequestLog.objects.all()

    fresh = Dataset(registry._dataset_registry["t_counted"])
    assert fresh.dfn is not counted.dfn and [n for n, _t in fresh.columns()] == ["path"]


def test_a_dashboard_card_and_page_build_the_query_only_to_read(client, staff, counted):
    _log(3)
    Metric(key="sc_m", name="M", dataset="t_counted", period_field="timestamp").save()
    layout = [{"id": "n", "type": "metric", "metric": "sc_m", "x": 0, "y": 0, "w": 3, "h": 2}]
    layout += [
        {
            "id": f"g{i}",
            "type": "metric_group",
            **own("sc_m"),
            "options": {"dimension": "method"},
            "x": 3 * (i % 4),
            "y": 2 + i,
            "w": 3,
            "h": 2,
        }
        for i in range(8)
    ]
    Dashboard(name="D", slug="sc-d", layout=layout).save()
    CALLS.clear()
    client.get("/smallstack/dashboards/d/sc-d/")
    assert CALLS["fn"] == 0  # the page draws no rows: it was 5 per card
    client.get("/smallstack/dashboards/d/sc-d/cells/n/")
    assert CALLS["fn"] <= 2  # was 35
    CALLS.clear()
    client.get("/smallstack/dashboards/d/sc-d/cells/g0/")
    assert CALLS["fn"] <= 3  # was 60


def test_a_goal_list_reads_each_goal_not_its_schema(client, staff, counted):
    _log(3)
    goals = []
    for n in range(6):
        Metric(key=f"sc_g{n}", name=f"G{n}", dataset="t_counted", period_field="timestamp").save()
        goals.append({"metric": f"sc_g{n}", "target": {"op": ">=", "value": 1}})
    GoalList(name="G", slug="sc-goals", sections=[{"title": "S", "goals": goals}]).save()
    client.get("/smallstack/dashboards/g/sc-goals/")
    CALLS.clear()
    client.get("/smallstack/dashboards/g/sc-goals/")
    assert CALLS["fn"] <= 2 * len(goals)  # a value and a trend each: it was 58 per goal
