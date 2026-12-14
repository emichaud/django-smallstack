"""Every response carries a conservative Permissions-Policy (main-review T1-10).

The live-site check warned that no page sent one. SmallStack uses none of the
powerful browser features it turns off, so a default policy costs nothing and
stops an injected or third-party script from asking for the camera, the
microphone or the visitor's location. ``SMALLSTACK_PERMISSIONS_POLICY``
changes it; blank sends none.
"""

from __future__ import annotations

import pytest
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_pages_send_the_default_policy() -> None:
    resp = Client(SERVER_NAME="localhost").get(reverse("login"))
    policy = resp["Permissions-Policy"]
    for feature in ("camera=()", "microphone=()", "geolocation=()", "payment=()", "usb=()"):
        assert feature in policy
    # Features SmallStack uses stay allowed: the dashboard playlist goes full screen.
    assert "fullscreen" not in policy and "clipboard" not in policy


def test_the_policy_is_a_setting(settings) -> None:
    settings.SMALLSTACK_PERMISSIONS_POLICY = "camera=()"
    assert Client(SERVER_NAME="localhost").get(reverse("login"))["Permissions-Policy"] == "camera=()"
    settings.SMALLSTACK_PERMISSIONS_POLICY = ""
    assert not Client(SERVER_NAME="localhost").get(reverse("login")).has_header("Permissions-Policy")


def test_a_view_can_set_its_own() -> None:
    from apps.smallstack.middleware import PermissionsPolicyMiddleware

    own = HttpResponse()
    own["Permissions-Policy"] = "geolocation=(self)"
    response = PermissionsPolicyMiddleware(lambda r: own)(RequestFactory().get("/"))
    assert response["Permissions-Policy"] == "geolocation=(self)"
