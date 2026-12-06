"""`schema()["filters"]` says two things about a filter's values that the
condition builder needs (evaluation 49, G2-8, G2-7, T2-13):

* ``nullable`` (model fields): whether the column can hold NULL, so *is empty*
  / *is not empty* are left off a column that never is;
* ``probed``: the choices are the values found in the data, not a declared
  list, so another value is legitimate ("no rows yet", and "other…" adds one)
  where a declared list's stranger is "not a value".

Read over HTTP, as the builders read it.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.db.models import F, Value
from django.db.models.functions import Concat
from django.urls import reverse

from apps.dashboards.models import Metric
from apps.datasets import core
from apps.datasets.registry import dataset

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def staff_client(client):
    user = User.objects.create_superuser("flags_admin", password="pw")
    User.objects.create_user("flags_other", password="pw")
    client.force_login(user)
    return client


@pytest.fixture
def people_ds(db):
    @dataset(
        "t_domain_people",
        label="Domain flags: people",
        enable_api=True,
        columns=[
            ("username", "string"),
            ("is_staff", "boolean"),
            ("email", "string"),
            ("last_login", "datetime"),
            ("date_joined", "datetime"),
            ("handle", "string"),
        ],
    )
    def _ds():
        return User.objects.annotate(handle=Concat(Value("@"), F("username")))

    return core.get_dataset("t_domain_people")


@pytest.fixture
def metrics_ds(db):
    @dataset("t_domain_metrics", label="Domain flags: metrics", enable_api=True, filterable=["format"])
    def _ds():
        return Metric.objects.all()

    return core.get_dataset("t_domain_metrics")


def _filters(client, key: str) -> dict[str, dict]:
    resp = client.get(reverse("datasets:schema", args=[key]))
    assert resp.status_code == 200, resp.content
    return {f["name"]: f for f in resp.json()["filters"]}


def test_nullable_follows_the_model_field(staff_client, people_ds):
    f = _filters(staff_client, "t_domain_people")
    assert f["is_staff"]["nullable"] is False
    assert f["date_joined"]["nullable"] is False
    assert f["last_login"]["nullable"] is True
    assert f["email"]["nullable"] is True
    # A computed column: unknown, so not said (a builder treats it as nullable).
    assert "nullable" not in f["handle"]


def test_probed_choices_are_marked_declared_ones_are_not(staff_client, people_ds, metrics_ds):
    people = _filters(staff_client, "t_domain_people")
    assert people["username"]["type"] == "choice"
    assert people["username"]["probed"] is True
    # A computed column's values are probed too.
    assert people["handle"].get("probed") is True
    # Booleans and dates have known domains: not probed.
    assert "probed" not in people["is_staff"]
    assert "probed" not in people["date_joined"]
    metrics = _filters(staff_client, "t_domain_metrics")
    assert metrics["format"]["choices"][1:]  # declared on the model
    assert "probed" not in metrics["format"]
