"""``datasets.W002``: a column declared with a type outside the vocabulary.

A downstream declared ``("team_name", "str")``. Nothing refused it, and every
type-driven rule misread it: ``team_name__icontains`` wasn't a lookup for a
"str" column, so it was an unknown flat key, ignored, and the filter returned
every row. The check names the column and the type that was meant.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.datasets import registry
from apps.datasets.checks import COLUMN_TYPES, check_dataset_column_types
from apps.datasets.registry import dataset

User = get_user_model()


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setattr(registry, "_dataset_registry", {})


def _declare(*columns):
    @dataset("t_w002", columns=list(columns))
    def _ds():
        return User.objects.all()


def test_an_unknown_type_is_named_with_the_type_meant(isolated):
    _declare(("username", "str"), ("is_staff", "bool"), ("email", "string"), "date_joined")
    warnings = check_dataset_column_types(None)
    assert [w.id for w in warnings] == ["datasets.W002", "datasets.W002"]
    assert "'username'" in warnings[0].msg and "'str'" in warnings[0].msg
    assert "Did you mean 'string'?" in warnings[0].hint
    assert "Did you mean 'boolean'?" in warnings[1].hint


def test_a_type_with_no_near_miss_still_lists_the_vocabulary(isolated):
    _declare(("username", "varchar(40)"))
    (warning,) = check_dataset_column_types(None)
    assert "Did you mean" not in warning.hint and "string, integer" in warning.hint


def test_every_type_the_model_resolves_to_is_accepted(isolated):
    _declare(*[(f"c{i}", t) for i, t in enumerate(COLUMN_TYPES)])
    assert check_dataset_column_types(None) == []


def test_the_framework_ships_no_dataset_the_check_flags():
    test_modules = {d.key for d in registry.all_defs() if ".tests." in getattr(d.fn, "__module__", "")}
    assert [w.obj for w in check_dataset_column_types(None) if w.obj not in test_modules] == []
