"""With the sidebar disabled, the admin top bar has the public site's Menu (main-review G6-1).

Below 1280px the topbar nav doesn't fit (a superuser's user menu, and with
it Sign out, went off-screen at 769-999px) and on a phone it was hidden with
no sidebar to fall back on. The Menu renders exactly the topbar nav's links.
"""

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


@pytest.mark.parametrize("role", ["super", "staff", "user"])
def test_the_menu_has_the_topbar_navs_links(settings, role) -> None:
    settings.SMALLSTACK_SIDEBAR_ENABLED = False
    flags = {"super": {"is_staff": True, "is_superuser": True}, "staff": {"is_staff": True}, "user": {}}[role]
    client = Client(SERVER_NAME="localhost")
    client.force_login(get_user_model().objects.create_user(f"c3_ns_{role}", f"{role}@x.test", "x", **flags))
    html = client.get("/smallstack/help/").content.decode()
    assert 'data-sidebar-state="disabled"' in html
    assert '<details class="topbar-menu">' in html
    menu = _hrefs(html, '<nav class="topbar-menu-panel"')
    bar = _hrefs(html, '<nav class="topbar-nav-auto"')
    assert bar and menu == bar, (menu, bar)
