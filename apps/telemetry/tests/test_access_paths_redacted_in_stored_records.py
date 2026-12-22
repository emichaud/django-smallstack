"""Gate G3-3 (minors-notes C6): log lines captured before the upgrade kept the
access API's user and group names (``Method Not Allowed:`` / ``Not Found:``
with ``…/api/access/users/<user>/groups/<group>/``), and every staff account
reads them in the log viewer. C4-7 redacts them as they are written, and
``activity 0007`` rewrote the request log; ``telemetry 0003`` rewrites the
stored log records' message, traceback and ``extra`` with the same redactor."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.telemetry.models import LogRecord

pytestmark = pytest.mark.django_db

PATH = "/smallstack/api/access/users/c6_secret_user/permissions/accounts.view_user/"
SAFE = "/smallstack/api/access/users/***/permissions/***/"


def _row(message, **kwargs):
    return LogRecord.objects.create(
        ts=timezone.now(), level="WARNING", level_no=30, logger="django.request", message=message, **kwargs
    )


def _migrate():
    module = importlib.import_module("apps.telemetry.migrations.0003_redact_route_params")
    module.redact_rows(django_apps, None)


def test_stored_records_lose_the_names_and_staff_cannot_read_them(client):
    old = _row(
        f"Method Not Allowed: {PATH}",
        exc_text=f'Traceback ... "PUT {PATH}"',
        extra={"request": f"<WSGIRequest: PUT '{PATH}'>", "status_code": 405, "nested": [PATH]},
    )
    in_extra_only = _row("request failed", extra={"path": "/tools/api/access/groups/c6-secret-team/permissions/x.y/"})
    other = _row("Not Found: /smallstack/api/access/users/", extra={"path": "/x/users/bob/groups/y/"})
    _migrate()
    old.refresh_from_db()
    assert old.message == f"Method Not Allowed: {SAFE}"
    assert "c6_secret_user" not in old.exc_text and SAFE in old.exc_text
    assert old.extra == {"request": f"<WSGIRequest: PUT '{SAFE}'>", "status_code": 405, "nested": [SAFE]}
    in_extra_only.refresh_from_db()
    assert in_extra_only.extra == {"path": "/tools/api/access/groups/***/permissions/***/"}
    other.refresh_from_db()
    assert other.message == "Not Found: /smallstack/api/access/users/"
    assert other.extra == {"path": "/x/users/bob/groups/y/"}
    # Read back where staff read it: the log viewer.
    staff = get_user_model().objects.create_user("c6-staff", "s@example.com", "pw-123456", is_staff=True)
    client.force_login(staff)
    page = client.get(reverse("telemetry:logs"), {"search": "Method"}).content.decode()
    assert "Method Not Allowed" in page and "c6_secret_user" not in page


def test_running_it_again_changes_nothing():
    row = _row(f"Not Found: {PATH}")
    _migrate()
    _migrate()
    row.refresh_from_db()
    assert row.message == f"Not Found: {SAFE}"
