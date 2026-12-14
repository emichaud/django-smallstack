"""The public header's Menu carries the same links as its bar (main-review D38)."""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

pytestmark = pytest.mark.django_db


def _hrefs(html: str, start: str) -> list[str]:
    i = html.index(start)
    block = html[i : html.index("</nav>", i)]
    return re.findall(r'<a href="([^"]+)"', block)


@pytest.mark.parametrize("role", ["anon", "user", "super"])
def test_the_menu_has_the_bars_links(role) -> None:
    client = Client(SERVER_NAME="localhost")
    if role != "anon":
        flags = {"is_staff": True, "is_superuser": True} if role == "super" else {}
        client.force_login(get_user_model().objects.create_user(f"c3_pub_{role}", f"{role}@x.test", "x", **flags))
    html = client.get("/").content.decode()
    assert '<details class="topbar-menu">' in html
    assert '<summary class="topbar-menu-toggle" aria-label="Menu">' in html
    menu = _hrefs(html, '<nav class="topbar-menu-panel"')
    bar = _hrefs(html, '<nav class="topbar-nav-auto"')
    assert bar and menu == bar
