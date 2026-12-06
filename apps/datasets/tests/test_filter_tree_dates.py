"""Date comparisons in the filter tree: whole days, relative days, empty text.

* ``between`` on dates stopped *before* its end date (``2026-01-01`` to
  ``2026-01-31`` left out the 31st) while numbers included theirs, so a monthly
  metric built in the condition builder quietly dropped a day.
* ``=`` with a date on a datetime column compared with midnight exactly and
  matched almost nothing.
* A value without a time now means that whole day on every comparison; a value
  with a time still compares at that instant.
* Relative days (``today-30d``) are worked out each time the filter applies, so
  a stored "older than 30 days" never goes stale.
* ``isnull`` on a text column also matches ``""``, how text fields store
  "no value".
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from django.db.models import DateField
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.activity.models import RequestLog
from apps.datasets.core import get_dataset
from apps.datasets.filter_tree import (
    FilterTreeError,
    compile_filter_tree,
    describe_filter_tree,
    relative_day,
    relative_day_label,
)
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db


@dataset(
    "t_tree_dates",
    columns=[("path", "string"), ("timestamp", "datetime"), ("day", "date"), ("ip_address", "string")],
    filterable=["path", "timestamp", "day", "ip_address"],
)
def _t_tree_dates(request=None):
    return RequestLog.objects.annotate(day=TruncDate("timestamp", output_field=DateField()))


def _ds():
    return get_dataset("t_tree_dates")


def _at(y, m, d, hh=0, mm=0):
    return timezone.make_aware(datetime(y, m, d, hh, mm))


def _log(path, when):
    row = RequestLog.objects.create(path=path, method="GET", status_code=200, response_time_ms=1)
    RequestLog.objects.filter(pk=row.pk).update(timestamp=when)


@pytest.fixture
def january():
    """Local times around the end of January 2026."""
    _log("jan30-late", _at(2026, 1, 30, 23, 30))
    _log("jan31-midnight", _at(2026, 1, 31, 0, 0))
    _log("jan31-late", _at(2026, 1, 31, 23, 59))
    _log("feb01-midnight", _at(2026, 2, 1, 0, 0))


def _paths(tree):
    return sorted(_ds().queryset(filter_tree=tree).values_list("path", flat=True))


# --- whole days ---------------------------------------------------------------


@pytest.mark.parametrize("field", ["timestamp", "day"])
def test_between_includes_the_whole_end_day(january, field):
    tree = {"field": field, "op": "between", "value": "2026-01-31", "value2": "2026-01-31"}
    assert _paths(tree) == ["jan31-late", "jan31-midnight"]
    month = {"field": field, "op": "between", "value": "2026-01-01", "value2": "2026-01-31"}
    assert _paths(month) == ["jan30-late", "jan31-late", "jan31-midnight"]


@pytest.mark.parametrize("field", ["timestamp", "day"])
def test_every_comparison_with_a_day_means_the_whole_day(january, field):
    def n(op, value):
        return len(_paths({"field": field, "op": op, "value": value}))

    assert n("=", "2026-01-31") == 2
    assert n("!=", "2026-01-31") == 2
    assert n(">", "2026-01-31") == 1  # from Feb 1
    assert n(">=", "2026-01-31") == 3
    assert n("<", "2026-01-31") == 1  # before Jan 31
    assert n("<=", "2026-01-31") == 3


def test_a_value_with_a_time_compares_at_that_instant(january):
    assert _paths({"field": "timestamp", "op": "=", "value": _at(2026, 1, 31).isoformat()}) == ["jan31-midnight"]
    inclusive = {
        "field": "timestamp",
        "op": "between",
        "value": _at(2026, 1, 31).isoformat(),
        "value2": _at(2026, 1, 31, 23, 59).isoformat(),
    }
    assert _paths(inclusive) == ["jan31-late", "jan31-midnight"]
    assert _paths({"field": "timestamp", "op": ">", "value": _at(2026, 1, 31).isoformat()}) == [
        "feb01-midnight",
        "jan31-late",
    ]


def test_a_bad_date_still_refuses():
    with pytest.raises(FilterTreeError, match=r"or a relative day \(today, today-30d"):
        _ds().count(filter_tree={"field": "timestamp", "op": "<", "value": "last tuesday"})
    with pytest.raises(FilterTreeError, match=r"filter\.value2: between needs a second value"):
        _ds().count(filter_tree={"field": "day", "op": "between", "value": "2026-01-01", "value2": ""})


# --- relative days ------------------------------------------------------------


def test_relative_day_arithmetic():
    today = date(2026, 3, 31)
    assert relative_day("today", today) == today
    assert relative_day("today-30d", today) == date(2026, 3, 1)
    assert relative_day("today+2w", today) == date(2026, 4, 14)
    assert relative_day("today-1m", today) == date(2026, 2, 28)  # the day clamps
    assert relative_day("today-13m", today) == date(2025, 2, 28)
    assert relative_day("today+1y", date(2028, 2, 29)) == date(2029, 2, 28)
    assert relative_day(" Today - 7 D ", today) == date(2026, 3, 24)
    for not_one in ("today-30x", "yesterday", "2026-01-01", "today-", 30, None):
        assert relative_day(not_one, today) is None


def test_relative_days_in_a_tree_are_worked_out_when_applied():
    now = timezone.now()
    _log("old", now - timedelta(days=40))
    _log("recent", now - timedelta(days=2))
    _log("today", now)
    assert _paths({"field": "timestamp", "op": "<", "value": "today-30d"}) == ["old"]
    assert _paths({"field": "timestamp", "op": "=", "value": "today"}) == ["today"]
    assert _paths({"field": "day", "op": ">=", "value": "today-1w"}) == ["recent", "today"]
    assert _paths({"field": "timestamp", "op": "between", "value": "today-3d", "value2": "today-1d"}) == ["recent"]


def test_a_pinned_today_moves_the_relative_day():
    q = compile_filter_tree(
        {"field": "d", "op": "<", "value": "today-30d"},
        columns={"d": "date"},
        filterable={"d"},
        today=date(2026, 3, 31),
    )
    assert q.children == [("d__lt", date(2026, 3, 1))]


def test_an_impossible_relative_day_refuses():
    with pytest.raises(FilterTreeError, match="outside the calendar"):
        _ds().count(filter_tree={"field": "day", "op": "<", "value": "today+99999y"})


def test_relative_days_read_as_words():
    assert relative_day_label("today-30d") == "30 days ago"
    assert relative_day_label("today+1w") == "1 week from now"
    assert relative_day_label("today") == "today"
    tree = {"field": "timestamp", "op": "<", "value": "today-3m"}
    assert describe_filter_tree(tree, {"timestamp": "Seen"}) == "Seen more than 3 months ago"


# --- empty text ---------------------------------------------------------------


def test_is_empty_on_text_also_matches_blank():
    RequestLog.objects.create(path="", method="GET", status_code=200, response_time_ms=1)
    RequestLog.objects.create(path="/x", method="GET", status_code=200, response_time_ms=1)
    ds = _ds()
    assert ds.count(filter_tree={"field": "path", "op": "isnull"}) == 1
    assert ds.count(filter_tree={"field": "path", "op": "isnull", "value": False}) == 1


def test_only_real_text_columns_compare_with_blank():
    """ip_address is typed "string" but is a GenericIPAddressField: not text."""
    assert _ds().text_column_names() == {"path"}
    RequestLog.objects.create(path="/x", method="GET", status_code=200, response_time_ms=1)
    assert _ds().count(filter_tree={"field": "ip_address", "op": "isnull"}) == 1


# --- the flat lookups (?<col>__gte=…, REST, MCP) agree --------------------------


def test_flat_date_lookups_take_whole_days_and_relative_days(january):
    ds = _ds()

    def paths(**filters):
        return sorted(ds.queryset(filters=filters).values_list("path", flat=True))

    assert paths(timestamp__lte="2026-01-31") == ["jan30-late", "jan31-late", "jan31-midnight"]
    assert paths(timestamp__gt="2026-01-31") == ["feb01-midnight"]
    assert paths(timestamp__gte="2026-01-31", timestamp__lt="2026-02-01") == ["jan31-late", "jan31-midnight"]
    assert paths(day__lte="2026-01-31") == ["jan30-late", "jan31-late", "jan31-midnight"]
    with pytest.raises(ValueError, match="isn't an ISO date or datetime"):
        ds.count(filters={"timestamp__gte": "soon"})


def test_flat_relative_lookup_narrows():
    now = timezone.now()
    _log("old", now - timedelta(days=40))
    _log("new", now)
    assert sorted(_ds().queryset(filters={"timestamp__lt": "today-30d"}).values_list("path", flat=True)) == ["old"]
    assert _ds().filter_problems({"timestamp__gte": "today-1w"}) == []
