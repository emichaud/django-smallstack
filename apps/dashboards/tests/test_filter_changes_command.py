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
KEY_MISMATCH = "t_filter_changes_mismatch"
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


@dataset(KEY_MISMATCH, label="Mismatch", columns=[("cost", "date")], filterable=["cost"])
def _mismatch(request=None):
    # A float declared as a date (datasets.W003): comparing it with a date raises.
    from django.db.models import FloatField, Value

    return RequestLog.objects.annotate(cost=Value(1.5, output_field=FloatField()))


def test_a_filter_whose_count_raises_is_named_and_the_list_goes_on(seeded):
    # V1-3 / W1-4: a stored filter whose count raises stopped the command with a
    # traceback, leaving every later filter unlisted.
    from apps.datasets.core import get_dataset

    raising = {"field": "cost", "op": ">", "value": "2026-01-01"}
    with pytest.raises(Exception) as exc:  # the precondition: counting it really raises
        get_dataset(KEY_MISMATCH).count(filter_tree=raising)
    assert not isinstance(exc.value, ValueError)  # not one the old command caught
    Metric.objects.bulk_create(
        [
            Metric(key="a_raises", name="A", dataset=KEY_MISMATCH, agg="count", filter_tree=raising),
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
    assert "can't be evaluated" in lines["metric a_raises"]
    assert lines["metric b_changed"].endswith("1 → 2 rows")
    assert "2 stored filter(s) checked" in out and "1 can't be applied or evaluated" in out


def test_a_filter_that_errored_on_0341_is_reported_as_a_change(seeded):
    # W1-7: 0.34.1 handed 9999-12-31T23:59 New York to the database as UTC and
    # overflowed, so the card showed an error; now it's clamped and counts.
    _metric("far", {"field": "timestamp", "op": "<=", "value": "9999-12-31T23:59"})
    out = _run()
    line = next(x for x in out.splitlines() if x.startswith("metric far "))
    assert "an error (OverflowError" in line and line.endswith("→ 5 rows")
    assert "can't be applied" not in out  # nothing refused: no "fix those filters" tail


def test_a_malformed_tree_reads_as_what_is_stored(seeded):
    Metric.objects.bulk_create([Metric(key="junk", name="J", dataset=KEY, agg="count", filter_tree={"weird": 1})])
    out = _run()
    line = next(x for x in out.splitlines() if x.startswith("metric junk "))
    assert "? ? None" not in line and '(not a condition: {"weird": 1})' in line


def test_a_filter_0341_could_not_count_reads_as_a_change_not_as_a_problem(seeded, monkeypatch):
    # X1-5 / W1-7: a value 0.34.1 couldn't coerce (a duration as text) made its
    # card an error then and counts now. That is a change, listed with the new
    # count, never "can't be evaluated" (which UPGRADING says to fix, forever).
    # The 0.34.1 reading is made to raise here as it does for such a value.
    from apps.dashboards.management.commands import dashboards_filter_changes as cmd

    stored = {"field": "cost", "op": "isnull", "value": False}  # counts fine today
    monkeypatch.setattr(cmd, "legacy_tree", lambda tree, types: {"field": "cost", "op": ">", "value": "2026-01-01"})
    Metric.objects.bulk_create(
        [Metric(key="was_error", name="E", dataset=KEY_MISMATCH, agg="count", filter_tree=stored)]
    )
    out = _run()
    line = next(x for x in out.splitlines() if x.startswith("metric was_error "))
    assert "an error (TypeError" in line and line.endswith("→ 5 rows")
    assert "can't be evaluated" not in out and "can't be applied" not in out


def test_a_condition_with_no_operator_says_so(seeded):
    Metric.objects.bulk_create(
        [Metric(key="no_op", name="N", dataset=KEY, agg="count", filter_tree={"and": [{"field": "path"}]})]
    )
    line = next(x for x in _run().splitlines() if x.startswith("metric no_op "))
    assert "Path (no operator): can't be applied" in line and "? None" not in line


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
