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


# Evaluation 56: T2-8 (startup asked a resolver), T2-9 (labels= on a declared
# measure), T2-11 (a broken resolver took pages down).


def test_building_the_mcp_tool_schemas_never_asks_a_resolver(finder: Finder) -> None:
    """The create/update metric and card tools' schemas are built at startup,
    before the first migrate: no resolver may be asked then (T2-8)."""
    from apps.dashboards.views import ComponentCRUDView, MetricCRUDView
    from apps.mcp.factory import _build_form_input_schema

    for view in (MetricCRUDView, ComponentCRUDView):
        _build_form_input_schema(view)
        _build_form_input_schema(view, include_pk=True)
    assert finder.asked == 0


class Broken:
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def get(self, key: str) -> Any:
        if self.mode == "raise":
            raise RuntimeError("the resolver's table is gone")
        return "junk"

    def all(self) -> Any:
        if self.mode == "raise":
            raise RuntimeError("the resolver's table is gone")
        return ["junk", None, 42]


@pytest.mark.parametrize("mode", ["raise", "junk"])
def test_a_broken_resolver_is_skipped_not_fatal(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr(registry, "_resolvers", [])
    add_resolver(Broken(mode))
    found = Finder(people())
    add_resolver(found)
    assert get_def("t_resolved") is not None  # the next resolver still answers
    assert get_def("t_nobody") is None
    assert "t_resolved" in {d.key for d in all_defs()}


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["raise", "junk"])
def test_a_broken_resolver_doesnt_take_pages_down(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from django.test import Client

    monkeypatch.setattr(registry, "_resolvers", [])
    add_resolver(Broken(mode))
    web = Client(SERVER_NAME="localhost", raise_request_exception=False)
    web.force_login(get_user_model().objects.create_user("t_staff", password="x", is_staff=True))
    for url in (
        "/smallstack/dashboards/",
        "/smallstack/goals/",
        "/smallstack/datasets/",
        "/smallstack/dashboards/api/datasets/",
    ):
        assert web.get(url).status_code == 200, url
    assert web.get("/smallstack/datasets/browse/t_nope_x/").status_code == 404


def test_labels_name_a_declared_measure_in_the_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    dfn = DatasetDef(
        key="t_lbl",
        fn=lambda: get_user_model().objects.all(),
        columns=[("id", "integer"), ("is_active", "boolean")],
        measures=[("active_share", "is_active", "id", "ratio", 3)],
        labels={"active_share": "Share active"},
    )
    monkeypatch.setitem(registry._dataset_registry, dfn.key, dfn)
    ds = get_dataset("t_lbl")
    assert ds is not None
    assert ds.column_label("active_share") == "Share active"
    column = next(c for c in ds.schema()["columns"] if c["name"] == "active_share")
    assert column["label"] == "Share active"
