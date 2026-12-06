"""`schema()["filters"]` must advertise widgets for COMPUTED columns too.

v0.21.11 made filters on computed (annotated) columns actually apply, but
`_build_filter_meta` needs a MODEL field, so a computed column declared
`filterable=` still produced no widget — a builder UI couldn't offer the
control even though the filter worked when passed. This closes that half.

The design constraint worth keeping in mind: in this framework a **choice
widget means an exact match** and a **text widget means `icontains`**.
A computed column's bare flat key compares exactly, so a high-cardinality
computed string is advertised as a text box whose ``param`` is
``<col>__icontains`` (the explicit lookup that does match substrings), not as
nothing: leaving it out hid it from the dashboards condition builder too,
where a team or player name is exactly what people filter on.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.db.models import (
    BooleanField,
    Case,
    CharField,
    Count,
    DateTimeField,
    F,
    Value,
    When,
)
from django.db.models.functions import Concat

from apps.datasets import core
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def widget_ds(db):
    @dataset(
        "t_computed_widgets",
        label="Computed widgets probe",
        columns=[
            ("username", "string"),
            ("answered", "boolean"),
            ("hours_band", "string"),
            ("seen_at", "datetime"),
            ("login_count", "integer"),
            ("handle", "string"),
        ],
        filterable=[
            "username",
            "answered",
            "hours_band",
            "seen_at",
            "login_count",
            "handle",
        ],
    )
    def _ds():
        return User.objects.annotate(
            answered=Case(
                When(is_staff=True, then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            ),
            hours_band=Case(
                When(is_staff=True, then=Value("business")),
                default=Value("after_hours"),
                output_field=CharField(),
            ),
            seen_at=Case(
                When(is_staff=True, then=F("date_joined")),
                default=F("date_joined"),
                output_field=DateTimeField(),
            ),
            login_count=Count("logentry"),
            handle=Concat(Value("@"), F("username"), output_field=CharField()),
        )

    return core.get_dataset("t_computed_widgets")


def _filters(ds) -> dict[str, dict]:
    return {f["name"]: f for f in ds.schema()["filters"]}


@pytest.fixture
def people(db):
    return [
        User.objects.create_user("staff_a", password="p", is_staff=True),
        User.objects.create_user("staff_b", password="p", is_staff=True),
        User.objects.create_user("plain_c", password="p", is_staff=False),
    ]


# --- the widgets we can honour ----------------------------------------------


def test_boolean_computed_column_gets_a_boolean_widget(widget_ds, people):
    meta = _filters(widget_ds)["answered"]
    assert meta["type"] == "boolean"
    assert meta["choices"] == [("", "All"), ("true", "Yes"), ("false", "No")]


def test_categorical_computed_column_gets_its_real_values(widget_ds, people):
    """The reported shape: `hours_band` is offered as a dropdown of the
    values actually present."""
    meta = _filters(widget_ds)["hours_band"]
    assert meta["type"] == "choice"
    assert [v for v, _ in meta["choices"]] == ["", "after_hours", "business"]


def test_datetime_computed_column_gets_presets_and_range(widget_ds, people):
    meta = _filters(widget_ds)["seen_at"]
    assert meta["type"] == "choice"
    assert meta["is_date"] is True
    assert ("week", "Past 7 days") in meta["choices"]
    assert meta["range"] is True  # half-open bounds advertised, as for model dates


def test_model_field_columns_are_unchanged(widget_ds, people):
    assert "username" in _filters(widget_ds)


# --- the cases we deliberately do NOT advertise ------------------------------


def test_aggregate_annotation_is_not_advertised(widget_ds, people):
    """A Count would need a GROUP BY over the table just to probe its domain,
    and the filter is a HAVING clause — offer nothing rather than pay that."""
    assert "login_count" not in _filters(widget_ds)


def test_high_cardinality_computed_string_is_a_contains_box(widget_ds, db):
    """Too many values for a dropdown: a text box that submits
    ``handle__icontains``, so it matches substrings as its placeholder says,
    with every string operator in the condition builder."""
    for i in range(_max() + 5):
        User.objects.create_user(f"user_{i:03d}", password="p")
    meta = _filters(widget_ds)["handle"]
    assert (meta["type"], meta["param"]) == ("text", "handle__icontains")
    assert "contains" in meta["ops"]
    assert widget_ds.count(filters={"handle__icontains": "USER_00"}) == 10
    assert widget_ds.count(filters={"handle": "@user_001"}) == 1  # the bare key stays exact
    assert widget_ds.count(filters={"handle": "user_001"}) == 0


def _max() -> int:
    return core.Dataset._COMPUTED_CHOICE_MAX


def test_unadvertised_computed_filter_still_applies(widget_ds, people):
    """The contract the omission rests on: not offered ≠ not supported."""
    assert widget_ds.count(filters={"handle": "@staff_a"}) == 1
    assert widget_ds.count(filters={"login_count": "0"}) == 3


# --- the round trip that makes the advertisement meaningful ------------------


@pytest.mark.parametrize("col", ["answered", "hours_band"])
def test_every_advertised_choice_actually_narrows(widget_ds, people, col):
    """A dropdown value the schema offers must work as a filter and select a
    strict subset — otherwise we are advertising a control that lies."""
    meta = _filters(widget_ds)[col]
    total = widget_ds.count()
    seen = 0
    for value, _label in meta["choices"]:
        if value == "":
            continue
        n = widget_ds.count(filters={col: value})
        assert 0 < n < total, f"{col}={value} selected {n} of {total}"
        seen += n
    assert seen == total, "the offered values should partition the rows"


# --- high-cardinality computed columns everywhere they're used (the NFL report) --


@pytest.fixture
def many(db):
    return [User.objects.create_user(f"team_{i:02d}", password="p") for i in range(_max() + 2)]


def test_every_param_the_schema_advertises_is_a_flat_key_that_applies(widget_ds, many):
    """A widget's ``param`` is what the browse bar submits: it must filter."""
    for meta in _filters(widget_ds).values():
        assert meta["param"] in (meta["name"], f"{meta['name']}__icontains"), meta
    assert widget_ds.count(filters={"handle__icontains": "team_1"}) == 10


def test_the_condition_builder_can_use_a_high_cardinality_computed_column(widget_ds, many):
    """The tree compiles `contains` to icontains, which an annotation takes like a field."""
    assert widget_ds.count(filter_tree={"field": "handle", "op": "contains", "value": "TEAM_0"}) == 10
    assert widget_ds.count(filter_tree={"field": "handle", "op": "=", "value": "@team_03"}) == 1
    assert widget_ds.count(filter_tree={"field": "handle", "op": "in", "value": ["@team_03", "@team_04"]}) == 2
    assert widget_ds.count(filter_tree={"field": "handle", "op": "!=", "value": "@team_03"}) == len(many) - 1


def test_a_high_cardinality_computed_number_is_an_exact_box(db, many):
    from django.db.models import IntegerField
    from django.db.models.functions import Cast

    @dataset("t_computed_number", columns=[("username", "string"), ("seq", "integer")], filterable=["seq"])
    def _ds():
        return User.objects.annotate(seq=Cast(F("id"), output_field=IntegerField()))

    ds = core.get_dataset("t_computed_number")
    meta = {f["name"]: f for f in ds.schema()["filters"]}["seq"]
    assert (meta["type"], meta["param"]) == ("number", "seq")
    assert ">" in meta["ops"] and "contains" not in meta["ops"]
    first = many[0].pk
    assert ds.count(filters={"seq": str(first)}) == 1
    assert ds.count(filters={"seq__gte": str(first)}) == len(many)


def test_the_browse_bar_renders_and_applies_the_contains_box(client, widget_ds, many):
    from django.urls import reverse

    client.force_login(User.objects.create_superuser("browse-admin", password="p"))
    url = reverse("datasets:browse", args=["t_computed_widgets"])
    page = client.get(url).content.decode()
    assert 'name="handle__icontains"' in page
    narrowed = client.get(url, {"handle__icontains": "team_1"})
    assert narrowed.status_code == 200
    assert narrowed.context["page_obj"].total_count == 10
    assert 'value="team_1"' in narrowed.content.decode()  # the box keeps what was typed


def test_make_a_metric_from_the_browse_bar_keeps_the_contains(widget_ds, many):
    from apps.datasets.views import DatasetBrowseView

    tree = DatasetBrowseView._tree_from_quick_filters(widget_ds, widget_ds.schema(), {"handle__icontains": "team_1"})
    assert tree == {"field": "handle", "op": "contains", "value": "team_1"}
    assert widget_ds.count(filter_tree=tree) == 10


def test_an_explicit_lookup_on_a_computed_column_doesnt_crash_the_page(client, widget_ds, people):
    """filter_problems checked lookups against the bare model, which has no
    annotations: `seen_at__gte` on a computed date was a 500, as was the box."""
    from django.urls import reverse

    client.force_login(User.objects.create_superuser("browse-admin2", password="p"))
    url = reverse("datasets:browse", args=["t_computed_widgets"])
    assert client.get(url, {"seen_at__gte": "2000-01-01"}).status_code == 200
    bad = client.get(url, {"seen_at__gte": "not a date"})
    assert bad.status_code == 200 and "isn&#x27;t an ISO date" in bad.content.decode()
