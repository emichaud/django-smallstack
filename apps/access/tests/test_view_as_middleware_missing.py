"""View as is on but its middleware isn't installed (Test Lab evaluation 48,
G3-2): a project with its own MIDDLEWARE list that predates View as. The check
warns (``access.W103``), a start is refused with the reason instead of
recording a ``view_as_started`` that nothing acts on, and the button is gone."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from apps.access import view_as
from apps.access.models import AccessEvent
from apps.access.system_checks import check_view_as_middleware

pytestmark = pytest.mark.django_db

User = get_user_model()
VIEW_AS = "apps.access.view_as.ViewAsMiddleware"
READ_ONLY = "apps.access.view_as.ViewAsReadOnlyMiddleware"


@pytest.fixture
def admin(client):
    user = User.objects.create_superuser("g32-admin", password="x")
    client.force_login(user)
    return user


@pytest.fixture
def alice():
    return User.objects.create_user("g32-alice", password="x")


def _without(settings, *names):
    return [m for m in settings.MIDDLEWARE if m not in names]


def test_the_check_warns_when_view_as_is_on_and_neither_middleware_is_installed(settings):
    with override_settings(MIDDLEWARE=_without(settings, VIEW_AS, READ_ONLY)):
        ids = [m.id for m in check_view_as_middleware(None)]
        assert ids == ["access.W103"]
        with override_settings(SMALLSTACK_VIEW_AS_ENABLED=False):
            assert check_view_as_middleware(None) == []  # off on purpose: nothing to say


@pytest.mark.parametrize("missing", [(VIEW_AS, READ_ONLY), (VIEW_AS,), (READ_ONLY,)])
def test_a_start_is_refused_and_nothing_recorded(client, admin, alice, settings, missing):
    with override_settings(MIDDLEWARE=_without(settings, *missing)):
        why = view_as.refusal(admin, alice)
        assert "middleware" in why.lower()
        response = client.post(reverse("access:view_as", args=[alice.pk]))
        assert response.status_code == 403
        assert not AccessEvent.objects.filter(kind=AccessEvent.Kind.VIEW_AS_STARTED).exists()
        assert view_as.SESSION_KEY not in client.session
        page = client.get(reverse("access:user_detail", args=[alice.pk])).content.decode()
        assert reverse("access:view_as", args=[alice.pk]) not in page


def test_with_the_middleware_installed_the_button_and_start_still_work(client, admin, alice):
    assert view_as.refusal(admin, alice) == ""
    page = client.get(reverse("access:user_detail", args=[alice.pk])).content.decode()
    assert reverse("access:view_as", args=[alice.pk]) in page
