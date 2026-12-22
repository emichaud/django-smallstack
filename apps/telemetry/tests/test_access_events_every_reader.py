"""Gate G1-2 (minors-notes C4): the access events in the log need
``accounts.view_user`` on every surface that reads LogRecord, not only the ones
C2-6 named. Explorer's Log records page (list, logger filter, detail) and
Django admin's changelist showed them to any staff account allowed in. The
rule now lives on the model's queryset (``LogRecord.objects.visible_to``),
which the admin's ``get_queryset`` applies and Explorer follows."""

from __future__ import annotations

import logging

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils import timezone

from apps.telemetry.models import LogRecord

pytestmark = pytest.mark.django_db

SECRET = "c4_SECRETGRP"


def _record(logger_name: str, message: str) -> LogRecord:
    return LogRecord.objects.create(
        ts=timezone.now(), level="WARNING", level_no=logging.WARNING, logger=logger_name, message=message
    )


@pytest.fixture
def explorer_urls(settings):
    settings.ROOT_URLCONF = "apps.telemetry.tests.explorer_logrecord_urls"


@pytest.fixture
def records(db):
    event = _record("apps.access.record", f"access: admin added c4_subj to group '{SECRET}'")
    other = _record("apps.webhooks.tasks", f"webhooks: delivery for {SECRET} retried")
    return event, other


def _staff(name: str, *, reader: bool, perms: tuple[str, ...] = ()) -> Client:
    user = get_user_model().objects.create_user(name, f"{name}@example.com", "pw-123456", is_staff=True)
    wanted = list(perms) + (["accounts.view_user"] if reader else [])
    for dotted in wanted:
        app, codename = dotted.split(".")
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app, codename=codename))
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    return client


def test_explorer_list_and_detail_hide_access_events(records, explorer_urls):
    event, other = records
    client = _staff("c4_plain", reader=False)
    page = client.get("/smallstack/explorer/telemetry/logrecord/")
    assert page.status_code == 200
    html = page.content.decode()
    assert "webhooks: delivery" in html and "added c4_subj" not in html
    assert "apps.webhooks.tasks" in html and "apps.access.record" not in html  # the logger filter's choices
    filtered = client.get("/smallstack/explorer/telemetry/logrecord/?logger=apps.access.record").content.decode()
    assert "added c4_subj" not in filtered
    assert client.get(f"/smallstack/explorer/telemetry/logrecord/{event.pk}/").status_code == 404
    assert client.get(f"/smallstack/explorer/telemetry/logrecord/{other.pk}/").status_code == 200


def test_explorer_shows_them_to_a_reader(records, explorer_urls):
    event, _ = records
    client = _staff("c4_reader", reader=True)
    assert "added c4_subj" in client.get("/smallstack/explorer/telemetry/logrecord/").content.decode()
    assert client.get(f"/smallstack/explorer/telemetry/logrecord/{event.pk}/").status_code == 200


def test_django_admin_changelist_hides_them(records):
    event, _ = records
    client = _staff("c4_admin", reader=False, perms=("telemetry.view_logrecord",))
    page = client.get("/admin/telemetry/logrecord/")
    assert page.status_code == 200
    html = page.content.decode()
    assert "webhooks: delivery" in html and "added c4_subj" not in html
    assert client.get(f"/admin/telemetry/logrecord/{event.pk}/change/").status_code in (302, 404)
    reader = _staff("c4_admin_reader", reader=True, perms=("telemetry.view_logrecord",))
    assert "added c4_subj" in reader.get("/admin/telemetry/logrecord/").content.decode()


def test_the_queryset_gate_and_an_internal_caller(records):
    event, other = records
    plain = get_user_model().objects.create_user("c4_qs", "q@example.com", "pw-123456", is_staff=True)
    assert list(LogRecord.objects.visible_to(plain).values_list("pk", flat=True)) == [other.pk]
    assert set(LogRecord.objects.visible_to(None).values_list("pk", flat=True)) == {event.pk, other.pk}
