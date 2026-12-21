"""Counting rows works whatever a model calls its primary key.

Counts were ``Count("id")``, so a model keyed on ``game_id`` (or Django's own
``Session``, keyed on ``session_key``) raised ``FieldError: Cannot resolve
keyword 'id'`` for every count metric, auto bucket and ``?count_by=``. They
count ``pk`` now.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from django.test import RequestFactory
from django.utils import timezone

from apps.datasets import registry
from apps.datasets.buckets import _derive_buckets
from apps.datasets.core import Dataset
from apps.datasets.registry import dataset
from apps.smallstack.api import _compute_aggregations

pytestmark = pytest.mark.django_db


@pytest.fixture
def sessions(monkeypatch):
    monkeypatch.setattr(registry, "_dataset_registry", {})
    soon, later = timezone.now() + timedelta(days=1), timezone.now() + timedelta(days=2)
    for n, when in enumerate((soon, soon, later)):
        Session.objects.create(session_key=f"k{n}".ljust(32, "x"), session_data="x", expire_date=when)

    @dataset("t_sessions", columns=["session_data", "expire_date"])
    def _ds():
        return Session.objects.all()

    return Dataset(registry._dataset_registry["t_sessions"])


def test_a_count_metric(sessions):
    assert sessions.scalar(agg="count") == 3


def test_a_count_split_by_a_column(sessions):
    series = sessions.series("session_data", agg="count")
    assert [(s["label"], s["value"]) for s in series] == [("x", 3)]


def test_auto_buckets(sessions):
    buckets = _derive_buckets(Session.objects.all(), {"field": "session_data", "auto": True})
    assert [b["key"] for b in buckets] == ["v:x"]


def test_count_by_over_the_api():
    Session.objects.create(session_key="a".ljust(32, "x"), session_data="x", expire_date=timezone.now())

    class Config:
        api_aggregate_fields: list[str] = []

        @staticmethod
        def _resolve_filter_fields():
            return ["session_data"]

    extra, error = _compute_aggregations(RequestFactory().get("/?count_by=session_data"), Session.objects.all(), Config)
    assert error is None and extra["counts"] == {"x": 1}


def test_a_bucketed_series(sessions):
    """The per-bucket counts of an auto dimension count ``pk`` too (main-review C1-1, T2-4)."""
    series = sessions.series(dimension={"field": "session_data", "auto": 3})
    assert [(s["key"], s["value"]) for s in series] == [("v:x", 3)]


def test_bucket_keys_are_not_sql_aliases(sessions):
    """A bucket key holds the stored value, so it can't be the column alias: a datetime
    or a value with a space or a quote is refused as an alias (main-review C1-2, T2-5)."""
    Session.objects.create(session_key="q".ljust(32, "x"), session_data="it's a -- value", expire_date=timezone.now())
    series = sessions.series(dimension={"field": "session_data", "auto": 3})
    assert sorted((s["label"], s["value"]) for s in series) == [("it's a -- value", 1), ("x", 3)]
    by_date = sessions.series(dimension={"field": "expire_date", "auto": 5})
    assert sum(s["value"] for s in by_date) == 4
