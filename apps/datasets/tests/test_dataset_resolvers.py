"""Datasets a project finds at lookup time (``add_resolver``), and ``labels=``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from apps.dashboards.models import Metric
from apps.datasets import registry
from apps.datasets.core import get_dataset, list_datasets
from apps.datasets.registry import DatasetDef, add_resolver, all_defs, get_def


def people(label: str = "Found later", key: str = "t_resolved") -> DatasetDef:
    return DatasetDef(
        key=key,
        fn=lambda: get_user_model().objects.values("username", "is_active"),
        label=label,
        columns=[("username", "string"), ("is_active", "boolean")],
        labels={"username": "Sign-in Name"},
    )


class Finder:
    def __init__(self, *defs: DatasetDef) -> None:
        self.defs = {d.key: d for d in defs}
        self.asked = 0

    def get(self, key: str) -> DatasetDef | None:
        self.asked += 1
        return self.defs.get(key)

    def all(self) -> list[DatasetDef]:
        self.asked += 1
        return list(self.defs.values())


@pytest.fixture
def finder(monkeypatch: pytest.MonkeyPatch) -> Iterator[Finder]:
    monkeypatch.setattr(registry, "_resolvers", [])
    found = Finder(people())
    add_resolver(found)
    yield found


def test_a_resolver_dataset_is_found_and_listed(finder: Finder) -> None:
    assert get_dataset("t_resolved") is not None
    assert "t_resolved" in {d["key"] for d in list_datasets()}
    assert get_def("t_nobody_has_this") is None


def test_a_change_shows_on_the_next_lookup(finder: Finder) -> None:
    finder.defs["t_resolved"] = people("Renamed")
    assert get_def("t_resolved").label == "Renamed"  # type: ignore[union-attr]
    finder.defs.clear()
    assert get_dataset("t_resolved") is None


def test_a_dataset_declared_in_code_wins(finder: Finder, monkeypatch: pytest.MonkeyPatch) -> None:
    declared = people("Declared", key="t_both")
    monkeypatch.setitem(registry._dataset_registry, "t_both", declared)
    finder.defs["t_both"] = people("Resolved", key="t_both")
    assert get_def("t_both") is declared
    assert [d.label for d in all_defs() if d.key == "t_both"] == ["Declared"]


def test_adding_a_resolver_twice_asks_it_once(finder: Finder) -> None:
    add_resolver(finder)
    assert [d.key for d in all_defs()].count("t_resolved") == 1


@pytest.mark.django_db
def test_startup_never_asks_a_resolver(finder: Finder) -> None:
    """Checks run before the first migrate, when a resolver's tables don't exist."""
    call_command("check")
    assert "t_resolved" not in {d.key for d in all_defs(dynamic=False)}
    assert finder.asked == 0


@pytest.mark.django_db
def test_a_metric_reads_a_resolver_dataset(finder: Finder) -> None:
    get_user_model().objects.create_user("ada", password="x")
    metric = Metric(key="t_people", name="People", dataset="t_resolved", agg="count")
    metric.full_clean()
    assert get_dataset(metric.dataset).scalar() == 1  # type: ignore[union-attr]


@pytest.mark.django_db
def test_labels_name_a_column_everywhere(finder: Finder) -> None:
    ds: Any = get_dataset("t_resolved")
    schema = ds.schema()
    for part in ("columns", "filters"):
        labels = {c["name"]: c["label"] for c in schema[part]}
        assert labels["username"] == "Sign-in Name"
        assert labels["is_active"] == "Is active"  # no label given: made from the name, as before
    assert "Sign-in Name" in ds.describe({"field": "username", "op": "=", "value": "ada"})
