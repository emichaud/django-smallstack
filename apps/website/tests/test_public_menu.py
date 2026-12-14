"""The public header's Menu carries the same links as its bar (main-review D38)."""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.tests.html_support import element, has_element, start_tag

pytestmark = pytest.mark.django_db


def _hrefs(html: str, cls: str) -> list[str]:
    return re.findall(r'<a href="([^"]+)"', element(html, "nav", cls))


@pytest.mark.parametrize("role", ["anon", "user", "super"])
def test_the_menu_has_the_bars_links(role) -> None:
    client = Client(SERVER_NAME="localhost")
    if role != "anon":
        flags = {"is_staff": True, "is_superuser": True} if role == "super" else {}
        client.force_login(get_user_model().objects.create_user(f"c3_pub_{role}", f"{role}@x.test", "x", **flags))
    html = client.get("/").content.decode()
    assert has_element(html, "details", "topbar-menu")
    toggle = start_tag(html, "summary", "topbar-menu-toggle")
    assert toggle and 'aria-label="Menu"' in toggle.group(0)
    menu = _hrefs(html, "topbar-menu-panel")
    bar = _hrefs(html, "topbar-nav-auto")
    assert bar and menu == bar
