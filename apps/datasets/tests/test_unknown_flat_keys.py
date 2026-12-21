"""An unknown flat filter key is refused, never every row.

Downstream-reported (v0.39.0): ``get_dataset("patients").rows(filters={"id":
5668})`` returned all 9,649 patients. ``id`` isn't a filter (the pk is no
column), and the Python path ignored any key it didn't know, so a lookup by id
read as a real answer. The filter tree and the MCP tool already refused such a
key; the Python API (rows / series / scalar / count / queryset) now does too.

The REST API keeps one deliberate tolerance: a browser following a link with
``utm_source`` gets its rows (the key names no column). A key on a real column
with a lookup it doesn't take is refused there too: it would show every row.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.datasets import core
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def users_ds(db):
    @dataset("t_flat_keys", label="Flat keys probe", columns=["username", "is_staff"], enable_api=True)
    def _ds():
        return User.objects.all()

    return core.get_dataset("t_flat_keys")


@pytest.fixture
def users_by_id_ds(db):
    """The documented way to look a row up by its key: name the pk in
    ``filterable=`` (a hidden filter: it filters without being a column)."""

    @dataset("t_flat_keys_pk", label="Flat keys by id", columns=["username"], filterable=["username", "id"])
    def _ds():
        return User.objects.all()

    return core.get_dataset("t_flat_keys_pk")


@pytest.fixture
def people(db):
    return [User.objects.create_user(f"u{i}", password="p", is_staff=i == 0) for i in range(3)]


@pytest.mark.parametrize(
    "call",
    [
        lambda ds, f: ds.rows(filters=f),
        lambda ds, f: ds.count(filters=f),
        lambda ds, f: ds.series("username", filters=f),
        lambda ds, f: ds.scalar(filters=f),
        lambda ds, f: ds.queryset(None, f),
    ],
    ids=["rows", "count", "series", "scalar", "queryset"],
)
def test_every_read_path_refuses_an_unknown_key(users_ds, people, call):
    with pytest.raises(ValueError, match="stauts: not a filter"):
        call(users_ds, {"stauts": "open"})


def test_an_unsupported_lookup_on_a_real_column_is_refused(users_ds, people):
    with pytest.raises(ValueError, match="has no 'isnull' lookup"):
        users_ds.count(filters={"username__isnull": "1"})


def test_the_pk_is_refused_with_the_way_to_filter_on_it(users_ds, people):
    with pytest.raises(ValueError, match=r"primary key filters only when the dataset's filterable= names it"):
        users_ds.rows(filters={"id": people[0].pk})


def test_a_pk_named_in_filterable_narrows_to_one_row(users_by_id_ds, people):
    rows = users_by_id_ds.rows(filters={"id": people[1].pk})
    assert [r["username"] for r in rows] == ["u1"]
    assert "id" not in users_by_id_ds.column_names(), "a hidden filter, not a displayed column"


@pytest.mark.parametrize("key, meant", [("pk", "id"), ("pk__gte", "id__gte")])
def test_pk_on_a_dataset_filtering_its_key_as_id_says_to_use_id(users_by_id_ds, people, key, meant):
    """Its filterable= already names the key: the advice to name it there was wrong
    (main-review C1-11, T4-3)."""
    with pytest.raises(ValueError) as err:
        users_by_id_ds.rows(filters={key: people[1].pk})
    assert f"{key}: use {meant} (this dataset filters its primary key as 'id')" in str(err.value)
    assert "filterable=[" not in str(err.value)


def test_blank_values_are_absent_and_known_keys_still_narrow(users_ds, people):
    assert users_ds.count(filters={"stauts": "", "other": None}) == 3
    assert users_ds.count(filters={"username": "u0"}) == 1


def test_a_choice_no_row_holds_narrows_to_nothing_rather_than_raising(users_ds, people):
    """Values are the flat pipeline's to judge; the key check doesn't add a
    choice check the Python API never had (zero rows is never every row)."""
    assert users_ds.count(filters={"username": "nobody"}) == 0


def test_series_sorts_by_label_as_by_category(users_ds, people):
    """Each group carries its category as ``label``, so a caller sorts by
    that name; it was a ValueError that didn't say which name to use."""
    by_label = users_ds.series("username", sort={"by": "label", "dir": "desc"})
    assert [g["label"] for g in by_label] == ["u2", "u1", "u0"]
    assert by_label == users_ds.series("username", sort={"by": "category", "dir": "desc"})
    with pytest.raises(ValueError, match=r"category \(the group's label\) or value"):
        users_ds.series("username", sort={"by": "name"})


# --- REST: a browser following a link vs. a caller reading data -------------


@pytest.fixture
def staff_client(client, db):
    admin = User.objects.create_user("ds_admin", password="x", is_staff=True, is_superuser=True)
    client.force_login(admin)
    return client


def test_rest_browser_drops_a_key_naming_no_column(staff_client, users_ds, people):
    resp = staff_client.get(reverse("datasets:rows", args=["t_flat_keys"]), {"utm_source": "mail", "username": "u0"})
    assert resp.status_code == 200, resp.content
    assert [r["username"] for r in resp.json()["results"]] == ["u0"]


def test_rest_browser_refuses_a_lookup_its_column_does_not_take(staff_client, users_ds, people):
    resp = staff_client.get(reverse("datasets:rows", args=["t_flat_keys"]), {"username__isnull": "1"})
    assert resp.status_code == 400


def test_rest_json_caller_is_still_told_about_any_unknown_key(staff_client, users_ds, people):
    resp = staff_client.get(
        reverse("datasets:rows", args=["t_flat_keys"]), {"utm_source": "mail"}, HTTP_ACCEPT="application/json"
    )
    assert resp.status_code == 400
    assert "utm_source" in resp.content.decode()
