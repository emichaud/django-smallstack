"""Gate G3-4 (minors-notes C6): Explorer's index card for Log records counted
every row (101) while its list showed a staff account without
``accounts.view_user`` only the ones it may read (70): the card counted
``_default_manager``, not the queryset the list uses. Cards now count through
the same hook as the list (the ModelAdmin's declared ``get_queryset``, here
``LogRecord.objects.visible_to(user)``), on the index, the group and app pages
and the single-model page."""

from __future__ import annotations

import logging
import re

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils import timezone

from apps.telemetry.models import LogRecord
from apps.telemetry.tests import explorer_logrecord_urls

pytestmark = pytest.mark.django_db


@pytest.fixture
def explorer_site(settings, monkeypatch):
    from apps.explorer import views

    settings.ROOT_URLCONF = "apps.telemetry.tests.explorer_logrecord_urls"
    monkeypatch.setattr(views, "explorer", explorer_logrecord_urls.site)
    return explorer_logrecord_urls.site


@pytest.fixture
def records(db):
    for i in range(3):
        LogRecord.objects.create(
            ts=timezone.now(), level="WARNING", level_no=logging.WARNING, logger="apps.access.record", message=f"a{i}"
        )
    for i in range(2):
        LogRecord.objects.create(
            ts=timezone.now(), level="WARNING", level_no=logging.WARNING, logger="apps.webhooks.tasks", message=f"w{i}"
        )


def _staff(name: str, *, reader: bool):
    user = get_user_model().objects.create_user(name, f"{name}@example.com", "pw-123456", is_staff=True)
    if reader:
        user.user_permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="view_user"))
    return user


def _card_count(user) -> int:
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    html = client.get("/smallstack/explorer/").content.decode()
    match = re.search(r'data-name="Log records"[^>]*data-count="(\d+)"', html)
    assert match, "no Log records card"
    return int(match.group(1))


def test_the_index_card_counts_what_the_list_shows(records, explorer_site):
    assert _card_count(_staff("c6_plain", reader=False)) == 2
    assert _card_count(_staff("c6_reader", reader=True)) == 5


def test_group_app_and_model_contexts_count_the_same(records, explorer_site):
    plain = _staff("c6_plain2", reader=False)
    assert [m.count for m in explorer_site.get_group_context("Telemetry", user=plain).models] == [2]
    assert [m.count for m in explorer_site.get_app_context("telemetry", user=plain).models] == [2]
    assert explorer_site.get_model_context("telemetry", "logrecord", user=plain).info.count == 2
    # No viewer: narrowed as for a signed-out one, not every row (G4-8).
    assert explorer_site.get_model_context("telemetry", "logrecord").info.count == 2


def test_the_example_model_page_lists_and_counts_only_visible_records(records, explorer_site, monkeypatch):
    from apps.explorer import registry

    monkeypatch.setattr(registry, "explorer", explorer_site)
    client = Client(SERVER_NAME="localhost")
    client.force_login(_staff("c6_plain3", reader=False))
    page = client.get("/smallstack/explorer/examples/model/telemetry/logrecord/")
    assert page.status_code == 200
    assert page.context["model_info"].count == 2
    assert sorted(r.message for r in page.context["object_list"]) == ["w0", "w1"]
