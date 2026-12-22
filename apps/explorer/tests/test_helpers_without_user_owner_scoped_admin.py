"""Gate G4-8 follow-up (minors-notes C8-3): called without ``user``, the
Explorer context helpers narrow a ModelAdmin-scoped model's rows as for a
signed-out viewer. An admin whose ``get_queryset`` compares an owner field to
``request.user`` can't take an ``AnonymousUser`` (``TypeError``); that call
gives no rows and one warning naming the model, not an exception: one per
helper call, though ``get_model_context`` asks the admin for its count and its
rows (G5-4). Given ``user=``, the helpers give that user's rows."""

from __future__ import annotations

import logging

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.urls import include, path

from apps.calendar.models import SavedCalendarView
from apps.explorer.registry import ExplorerSite

pytestmark = pytest.mark.django_db


class OwnedViewsAdmin(admin.ModelAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).filter(owner=request.user)


site = ExplorerSite()
site.register(SavedCalendarView, OwnedViewsAdmin, group="C8 Owned")
site.build_crud_classes()

urlpatterns = [path("smallstack/", include(site.get_url_patterns()))]


@pytest.fixture
def owned(settings):
    settings.ROOT_URLCONF = __name__
    users = get_user_model().objects
    alice = users.create_user("c8_alice", "a@example.com", "pw-123456", is_staff=True)
    bob = users.create_user("c8_bob", "b@example.com", "pw-123456", is_staff=True)
    SavedCalendarView.objects.create(owner=alice, name="a1")
    SavedCalendarView.objects.create(owner=alice, name="a2")
    SavedCalendarView.objects.create(owner=bob, name="b1")
    return alice


def test_without_user_no_rows_one_warning_no_error(owned, caplog):
    with caplog.at_level(logging.WARNING, logger="apps.explorer.registry"):
        ctx = site.get_model_context("smallstack_calendar", "savedcalendarview")
    assert ctx.info.count == 0 and list(ctx.object_list) == []
    warnings = [r.getMessage() for r in caplog.records if r.name == "apps.explorer.registry"]
    assert len(warnings) == 1  # one per call, though the count and the rows each ask the admin (G5-4)
    assert all("smallstack_calendar.savedcalendarview" in w and "user=" in w for w in warnings)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="apps.explorer.registry"):
        assert [m.count for m in site.get_group_context("C8 Owned").models] == [0]
    assert len([r for r in caplog.records if r.name == "apps.explorer.registry"]) == 1


def test_with_user_that_users_rows(owned):
    ctx = site.get_model_context("smallstack_calendar", "savedcalendarview", user=owned)
    assert ctx.info.count == 2
    assert sorted(v.name for v in ctx.object_list) == ["a1", "a2"]
