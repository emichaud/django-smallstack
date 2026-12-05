"""The backups dataset and calendar are superuser-only, like the Backups pages
(Test Lab evaluation 48, G2-4).

The pages and the dashboard card were made superuser-only, but the bundled
``smallstack_backups`` dataset (REST, browse, MCP) and its calendar still
listed every backup to any staff account.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from apps.calendar.core import can_view, get_calendar, visible_calendars
from apps.datasets.registry import get_def, user_may_read
from apps.smallstack.models import BackupRecord

pytestmark = pytest.mark.django_db

User = get_user_model()
KEY = "smallstack_backups"


@pytest.fixture
def staff():
    user = User.objects.create_user("g24-staff", password="x", is_staff=True)
    user.user_permissions.set(Permission.objects.all())  # every permission, still not a superuser
    return user


@pytest.fixture
def root():
    return User.objects.create_superuser("g24-root", password="x")


@pytest.fixture(autouse=True)
def a_backup():
    BackupRecord.objects.create(filename="db-g24.sqlite3", file_size=1, duration_ms=1, status="success")


ROUTES = ["rows", "schema", "series", "scalar", "cells", "browse"]


@pytest.mark.parametrize("route", ROUTES)
def test_staff_are_refused_every_dataset_route(client, staff, route):
    client.force_login(staff)
    response = client.get(reverse(f"datasets:{route}", kwargs={"key": KEY}), SERVER_NAME="localhost")
    assert response.status_code in (403, 404)
    assert b"db-g24.sqlite3" not in response.content


def test_staff_dont_see_it_listed_anywhere(client, staff):
    client.force_login(staff)
    assert not user_may_read(get_def(KEY), staff)
    for name in ("datasets:list", "datasets:browse-index", "calendar_api_list"):
        body = client.get(reverse(name), SERVER_NAME="localhost").content
        assert KEY.encode() not in body, name
    assert not can_view(staff, get_calendar(KEY))
    assert KEY not in [c.key for c in visible_calendars(staff)]
    response = client.get(reverse("calendar_api_dataset_events", kwargs={"key": KEY}), SERVER_NAME="localhost")
    assert b"db-g24.sqlite3" not in response.content


def test_a_superuser_still_reads_it(client, root):
    client.force_login(root)
    assert user_may_read(get_def(KEY), root)
    assert can_view(root, get_calendar(KEY))
    response = client.get(reverse("datasets:rows", kwargs={"key": KEY}), SERVER_NAME="localhost")
    assert response.status_code == 200
    assert b"db-g24.sqlite3" in response.content


def test_the_api_tokens_dataset_is_unchanged_for_staff(staff):
    # Only the backups dataset moved; the token dataset keeps its model gate.
    assert user_may_read(get_def("smallstack_api_tokens"), staff)
