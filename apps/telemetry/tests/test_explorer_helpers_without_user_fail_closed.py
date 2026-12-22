"""Gate G4-8 (minors-notes C8): Explorer's context helpers
(``get_group_context``, ``get_app_context``, ``get_model_context``) called
without ``user=`` counted and listed every row, even of a model whose
ModelAdmin narrows its rows by viewer. The composability doc's own example
called them that way, so a page copied from it onto Log records showed the
access events to any staff account. Without ``user`` they now narrow those
rows as for a signed-out viewer; ``user=request.user`` gives the viewer's."""

from __future__ import annotations

import logging

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.telemetry.models import LogRecord
from apps.telemetry.tests import explorer_logrecord_urls

pytestmark = pytest.mark.django_db


@pytest.fixture
def site(settings):
    settings.ROOT_URLCONF = "apps.telemetry.tests.explorer_logrecord_urls"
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


def test_no_user_hides_the_access_events(records, site):
    assert [m.count for m in site.get_group_context("Telemetry").models] == [2]
    assert [m.count for m in site.get_app_context("telemetry").models] == [2]
    ctx = site.get_model_context("telemetry", "logrecord")
    assert ctx.info.count == 2
    assert sorted(r.message for r in ctx.object_list) == ["w0", "w1"]


def test_a_superuser_given_as_user_sees_every_row(records, site):
    root = get_user_model().objects.create_superuser("c8-root", "c8@example.com", "pw-123456")
    ctx = site.get_model_context("telemetry", "logrecord", user=root)
    assert ctx.info.count == 5 and ctx.object_list.count() == 5
