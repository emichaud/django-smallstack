"""SMALLSTACK_TOPBAR_NAV_ALWAYS defaults to True everywhere (main-review D26, G6-5)."""

from __future__ import annotations

from django.test import RequestFactory


def test_a_settings_module_without_it_gets_true(settings, db) -> None:
    from django.contrib.auth.models import AnonymousUser

    from apps.smallstack.context_processors import branding

    del settings.SMALLSTACK_TOPBAR_NAV_ALWAYS
    request = RequestFactory().get("/")
    request.user = AnonymousUser()
    assert branding(request)["smallstack_topbar_nav_always"] is True
