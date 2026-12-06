"""``manage.py dashboards_filter_changes`` (G3-7): every stored filter whose
count the 0.35 date rules change, old → new, across metrics, saved cards and
dashboard cells, and nothing else."""

from __future__ import annotations

from datetime import datetime
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command

from apps.activity.models import RequestLog
from apps.dashboards.models import Component, Dashboard, Metric
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db
KEY = "t_filter_changes"
NY = ZoneInfo("America/New_York")


@dataset(KEY, label="Filter changes", columns=["path", "timestamp"], filterable=["path", "timestamp"])
def _log(request=None):
    return RequestLog.objects.all()


def _row(at: datetime, path: str = "/x") -> None:
    row = RequestLog.objects.create(path=path, method="GET", status_code=200, response_time_ms=1)
    RequestLog.objects.filter(pk=row.pk).update(timestamp=at)


@pytest.fixture
def seeded(settings):
    settings.TIME_ZONE = "America/New_York"
    for at in (
        datetime(2026, 1, 31, 0, 0),
        datetime(2026, 1, 31, 12, 0),
        datetime(2026, 2, 1, 0, 0),
        datetime(2026, 1, 15, 10, 0),
    ):
        _row(at.replace(tzinfo=NY))
    _row(datetime(2026, 1, 10, 9, 0, tzinfo=NY), path="")


def _metric(key: str, tree: dict) -> None:
    Metric.objects.create(key=key, name=key, dataset=KEY, agg="count", filter_tree=tree)


def _run(*args: str) -> str:
    out = StringIO()
    call_command("dashboards_filter_changes", *args, stdout=out)
    return out.getvalue()


def test_lists_each_changed_filter_with_old_and_new_counts(seeded):
    _metric("between_days", {"field": "timestamp", "op": "between", "value": "2026-01-01", "value2": "2026-01-31"})
    _metric("eq_day", {"field": "timestamp", "op": "=", "value": "2026-01-31"})
    _metric(
        "between_timed",
        {"field": "timestamp", "op": "between", "value": "2026-01-01T00:00", "value2": "2026-01-31T00:00"},
    )
    _metric("empty_path", {"field": "path", "op": "isnull", "value": True})
    _metric("unchanged", {"field": "timestamp", "op": ">=", "value": "2026-01-01"})
    Component.objects.create(
        name="Card",
        key="ne_card",
        type="metric",
        dataset=KEY,
        agg="count",
        filter_tree={"field": "timestamp", "op": "!=", "value": "2026-01-31"},
    )
    board = Dashboard.objects.create(slug="fc", name="FC")
    Dashboard.objects.filter(pk=board.pk).update(
        layout=[
            {
                "id": "c1",
                "type": "metric",
                "dataset": KEY,
                "agg": "count",
                "x": 0,
                "y": 0,
                "w": 3,
                "h": 2,
                "filter_tree": {"field": "timestamp", "op": ">", "value": "2026-01-31"},
            },
        ]
    )

    out = _run()
    lines = {line.split(" (")[0]: line for line in out.splitlines() if " (" in line}
    assert lines["metric between_days"].endswith("2 → 4 rows")
    assert lines["metric eq_day"].endswith("1 → 2 rows")
    assert lines["metric between_timed"].endswith("2 → 3 rows")  # G3-1: a timed high end changes too
    assert lines["metric empty_path"].endswith("0 → 1 rows")
    assert lines["card ne_card"].endswith("4 → 3 rows")
    assert lines["dashboard cell fc#c1"].endswith("2 → 1 rows")
    assert "metric unchanged" not in lines
    assert "6 count differently" in out

    assert "metric unchanged" in _run("--all")


def test_a_filter_that_cant_be_applied_is_named_not_fatal(seeded):
    Metric.objects.bulk_create(
        [Metric(key="broken", name="B", dataset=KEY, agg="count", filter_tree={"field": "nope", "op": "=", "value": 1})]
    )
    assert "can't be applied" in _run()


def test_a_filter_whose_count_raises_is_named_and_the_list_goes_on(seeded):
    # V1-3: 0.34.1 saved this; counting it raised OverflowError and the command
    # stopped with a traceback, leaving every later filter unlisted.
    Metric.objects.bulk_create(
        [
            Metric(
                key="a_far",
                name="A",
                dataset=KEY,
                agg="count",
                filter_tree={"field": "timestamp", "op": "<=", "value": "9999-12-31T23:59"},
            ),
            Metric(
                key="b_changed",
                name="B",
                dataset=KEY,
                agg="count",
                filter_tree={"field": "timestamp", "op": "=", "value": "2026-01-31"},
            ),
        ]
    )
    out = _run("--all")
    lines = {line.split(" (")[0]: line for line in out.splitlines() if " (" in line}
    assert "metric a_far" in lines
    assert lines["metric b_changed"].endswith("1 → 2 rows")
    assert "2 stored filter(s) checked" in out


# -- T1-8: sc new metric without --user says what's missing ----------------------------------------


def test_sc_new_metric_without_user_says_to_pass_user(seeded, django_user_model):
    from django.core.management.base import CommandError

    with pytest.raises(CommandError) as exc:
        call_command("sc", "new", "metric", "--name=X", "--key=fc_x", f"--dataset={KEY}", "--agg=count")
    assert "pass --user <username>" in str(exc.value)

    django_user_model.objects.create_superuser(username="fc_admin", email="fc@example.com", password="x")
    out = StringIO()
    call_command(
        "sc",
        "new",
        "metric",
        "--name=X",
        "--key=fc_x",
        f"--dataset={KEY}",
        "--agg=count",
        "--user",
        "fc_admin",
        stdout=out,
    )
    assert Metric.objects.filter(key="fc_x").exists()
