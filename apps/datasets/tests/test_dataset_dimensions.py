"""``@dataset(dimensions=…)``: a number column that is a category.

A pod, store or floor number, or a fiscal year, is an integer but not a
quantity. Every number column was a measure, so builders left it out of
group-by, and the only way in was declaring it ``"string"``, which
``datasets.W003`` flags. ``dimensions=`` sets the role and keeps the type.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.db.models import IntegerField, Value

from apps.datasets import registry
from apps.datasets.checks import check_dataset_column_types
from apps.datasets.core import Dataset, _ConfigAdapter
from apps.datasets.registry import dataset

User = get_user_model()


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setattr(registry, "_dataset_registry", {})


def _podded():
    return User.objects.annotate(pod=Value(3, output_field=IntegerField()), seats=Value(8, output_field=IntegerField()))


def _declare(columns, **kwargs) -> Dataset:
    @dataset("t_dims", columns=columns, filterable=["pod"], **kwargs)
    def _ds():
        return _podded()

    return Dataset(registry._dataset_registry["t_dims"])


def _roles(ds: Dataset) -> dict[str, tuple[str, str]]:
    return {c["name"]: (c["type"], c["role"]) for c in ds.schema()["columns"] if not c.get("computed")}


@pytest.mark.django_db
def test_a_number_column_is_a_measure_unless_listed(isolated):
    roles = _roles(_declare([("pod", "integer"), ("seats", "integer")]))
    assert roles["pod"] == ("integer", "measure") and roles["seats"] == ("integer", "measure")
    registry._dataset_registry.clear()
    ds = _declare([("pod", "integer"), ("seats", "integer")], dimensions=["pod"])
    roles = _roles(ds)
    assert roles["pod"] == ("integer", "dimension") and roles["seats"] == ("integer", "measure")
    assert _ConfigAdapter(ds).api_aggregate_fields == ["seats"]
    assert check_dataset_column_types(None) == []


@pytest.mark.django_db
def test_a_listed_dimension_keeps_its_number_filters(isolated):
    User.objects.create_user("dim_u", "dim@x.test", "x")
    ds = _declare([("pod", "integer")], dimensions=["pod"])
    assert len(ds.rows(filters={"pod__gte": "3"}, limit=None)) == User.objects.count()
    assert ds.rows(filters={"pod__gte": "4"}, limit=None) == []


def test_w003_on_a_number_declared_string_points_at_dimensions(isolated):
    _declare([("pod", "string")])
    warnings = check_dataset_column_types(None)
    assert [w.id for w in warnings] == ["datasets.W003"]
    assert "dimensions=['pod']" in warnings[0].hint


def test_a_dimensions_entry_that_names_no_number_column_is_w004(isolated):
    _declare([("pod", "integer"), "username"], dimensions=["pod", "username", "no_such"])
    warnings = check_dataset_column_types(None)
    assert [w.id for w in warnings] == ["datasets.W004", "datasets.W004"]
    assert "'username'" in warnings[0].msg and "string column" in warnings[0].msg
    assert "'no_such'" in warnings[1].msg and "no such column" in warnings[1].msg


@pytest.mark.parametrize("arg", ["dimensions", "free_text", "filterable", "columns"])
def test_a_column_list_given_as_one_string_is_refused_at_import(isolated, arg):
    """``dimensions="pod"`` was split into letters: one W004 a character, and pod stayed a
    measure. A list-of-columns argument given a bare string is refused, naming the list
    form (main-review C1-10, T1-1)."""
    kwargs = {"columns": ["pod"], arg: "pod"}
    with pytest.raises(ValueError, match=rf"{arg}=\['pod'\]"):

        @dataset("t_dims_str", **kwargs)
        def _ds():
            return _podded()

    assert "t_dims_str" not in registry._dataset_registry
