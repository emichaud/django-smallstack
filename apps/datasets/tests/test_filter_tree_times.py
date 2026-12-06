"""A ``time`` column (a time of day) compares like a number: before, after and
between, in the filter tree and as flat ``<col>__gte`` lookups. It was offered
the text operators (``contains``), so "after 09:00" couldn't be written."""

from __future__ import annotations

from datetime import datetime, time

import pytest
from django.db.models import TimeField
from django.db.models.functions import TruncTime
from django.utils import timezone

from apps.activity.models import RequestLog
from apps.datasets.core import get_dataset
from apps.datasets.filter_tree import FilterTreeError, ops_for_type
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db


@dataset(
    "t_tree_times",
    columns=[("path", "string"), ("at", "time")],
    filterable=["path", "at"],
)
def _t_tree_times(request=None):
    return RequestLog.objects.annotate(at=TruncTime("timestamp", output_field=TimeField()))


def _ds():
    return get_dataset("t_tree_times")


@pytest.fixture
def day():
    for path, hh, mm in [("early", 8, 15), ("nine", 9, 0), ("noon", 12, 0), ("late", 17, 45)]:
        row = RequestLog.objects.create(path=path, method="GET", status_code=200, response_time_ms=1)
        when = timezone.make_aware(datetime(2026, 1, 5, hh, mm), timezone.get_current_timezone())
        RequestLog.objects.filter(pk=row.pk).update(timestamp=when)


def _paths(*, tree=None, filters=None):
    return sorted(_ds().queryset(filters=filters, filter_tree=tree).values_list("path", flat=True))


def test_time_offers_comparisons_not_text_operators():
    ops = ops_for_type("time")
    assert {">", ">=", "<", "<=", "between"} <= set(ops)
    assert "contains" not in ops and "period" not in ops


@pytest.mark.parametrize(
    "op, value, value2, expected",
    [
        (">=", "09:00", None, ["late", "nine", "noon"]),
        (">", "09:00", None, ["late", "noon"]),
        ("<", "09:00", None, ["early"]),
        ("between", "09:00", "12:00", ["nine", "noon"]),  # both ends included
        ("=", "12:00:00", None, ["noon"]),
        ("in", ["08:15", "17:45"], None, ["early", "late"]),
    ],
)
def test_the_tree_compares_times_of_day(day, op, value, value2, expected):
    leaf = {"field": "at", "op": op, "value": value}
    if value2 is not None:
        leaf["value2"] = value2
    assert _paths(tree=leaf) == expected


def test_a_value_that_isnt_a_time_is_refused():
    with pytest.raises(FilterTreeError, match="time of day"):
        _ds().queryset(filter_tree={"field": "at", "op": ">", "value": "nine-ish"})


def test_contains_on_a_time_is_refused():
    with pytest.raises(FilterTreeError, match="does not apply"):
        _ds().queryset(filter_tree={"field": "at", "op": "contains", "value": "09"})


def test_flat_lookups_compare_times(day):
    assert _paths(filters={"at__gte": "12:00"}) == ["late", "noon"]
    assert _paths(filters={"at__lt": "09:00"}) == ["early"]
    assert _paths(filters={"at__gt": time(9, 0), "at__lte": "17:00"}) == ["noon"]


def test_a_flat_lookup_that_isnt_a_time_is_refused():
    with pytest.raises(ValueError, match="time of day"):
        _paths(filters={"at__gte": "noonish"})


def test_the_schema_advertises_the_time_lookups():
    meta = next(f for f in _ds().schema()["filters"] if f["name"] == "at")
    assert meta["lookups"] == ["gte", "gt", "lte", "lt"] and "contains" not in meta["ops"]
