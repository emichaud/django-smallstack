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
    test_modules = {d.key for d in registry.all_defs(dynamic=False) if ".tests." in getattr(d.fn, "__module__", "")}
    assert [w.obj for w in check_dataset_column_types(None) if w.obj not in test_modules] == []


# -- T1-12: case and whitespace variants, and "number" ------------------------------------------


def _declare_over(qs_fn, *columns):
    @dataset("t_w002", columns=list(columns))
    def _ds():
        return qs_fn()


def _scored():
    from django.db.models import FloatField, Value

    return User.objects.annotate(score=Value(1.5, output_field=FloatField()))


@pytest.mark.parametrize(
    "spelling,meant",
    [("Integer", "integer"), ("STRING", "string"), ("float ", "float"), ("Date", "date"), ("datetime ", "datetime")],
)
def test_a_case_or_whitespace_variant_names_the_type(isolated, spelling, meant):
    _declare(("username", spelling))
    (warning,) = check_dataset_column_types(None)
    assert warning.id == "datasets.W002" and f"Did you mean {meant!r}?" in warning.hint


def test_number_means_the_annotations_own_number_type(isolated):
    _declare_over(_scored, ("score", "number"))
    (warning,) = check_dataset_column_types(None)
    assert "Did you mean 'float'?" in warning.hint


def test_number_on_an_integer_field_means_integer(isolated):
    _declare(("id", "number"))
    (warning,) = check_dataset_column_types(None)
    assert "Did you mean 'integer'?" in warning.hint


# -- G1-5: datasets.W003, a real type that contradicts the field ---------------------------------


def test_a_type_that_contradicts_the_annotation_is_flagged(isolated):
    _declare_over(_scored, ("score", "date"), ("username", "integer"))
    warnings = check_dataset_column_types(None)
    assert [w.id for w in warnings] == ["datasets.W003", "datasets.W003"]
    assert "'score'" in warnings[0].msg and "float field" in warnings[0].msg
    assert "Declare it as 'float'" in warnings[0].hint
    assert "'username'" in warnings[1].msg and "Declare it as 'string'" in warnings[1].hint


def test_compatible_declarations_are_not_flagged(isolated):
    # A number declared as another number, a pk as an integer, a matching type.
    _declare_over(_scored, ("score", "decimal"), ("id", "integer"), ("date_joined", "datetime"), ("email", "string"))
    assert check_dataset_column_types(None) == []


@pytest.mark.django_db
def test_manage_py_check_lists_w003(isolated):
    from io import StringIO

    from django.core.management import call_command

    _declare_over(_scored, ("score", "date"))
    out, err = StringIO(), StringIO()
    call_command("check", stdout=out, stderr=err)
    assert "datasets.W003" in out.getvalue() + err.getvalue()


def test_w002_says_what_a_mistyped_column_now_does(isolated):
    # V1-5: the lookups are no longer ignored (every row); text ones apply, the rest are refused.
    _declare(("username", "str"))
    (warning,) = check_dataset_column_types(None)
    assert "read as text" in warning.msg and "refused" in warning.msg
    assert "ignored" not in warning.msg and "every row" not in warning.msg
