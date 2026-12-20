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

from apps.smallstack.tests.html_support import element, has_element

pytestmark = pytest.mark.django_db


def _hrefs(html: str, cls: str) -> list[str]:
    return re.findall(r'<a href="([^"]+)"', element(html, "nav", cls))


@pytest.mark.parametrize("role", ["super", "staff", "user"])
def test_the_menu_has_the_topbar_navs_links(settings, role) -> None:
    settings.SMALLSTACK_SIDEBAR_ENABLED = False
    flags = {"super": {"is_staff": True, "is_superuser": True}, "staff": {"is_staff": True}, "user": {}}[role]
    client = Client(SERVER_NAME="localhost")
    client.force_login(get_user_model().objects.create_user(f"c3_ns_{role}", f"{role}@x.test", "x", **flags))
    html = client.get("/smallstack/help/").content.decode()
    assert 'data-sidebar-state="disabled"' in html
    assert has_element(html, "details", "topbar-menu")
    menu = _hrefs(html, "topbar-menu-panel")
    bar = _hrefs(html, "topbar-nav-auto")
    assert bar and menu == bar, (menu, bar)


def _render_with_block(user) -> str:
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.template import engines
    from django.test import RequestFactory

    request = RequestFactory().get("/smallstack/help/", SERVER_NAME="localhost")
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = user
    template = engines["django"].from_string(
        '{% extends "smallstack/base.html" %}{% block sidebar_state %}disabled{% endblock %}'
        "{% block content %}x{% endblock %}"
    )
    return template.render({}, request)


@pytest.mark.parametrize("role", ["super", "user"])
def test_a_page_disabling_the_sidebar_with_the_block_gets_the_menu(role) -> None:
    """G8-1: navigation.md recommends ``{% block sidebar_state %}disabled{% endblock %}``;
    such a page got no Menu, because the topbar include can't see the block."""
    flags = {"is_staff": True, "is_superuser": True} if role == "super" else {}
    user = get_user_model().objects.create_user(f"c3_blk_{role}", f"b{role}@x.test", "x", **flags)
    html = _render_with_block(user)
    assert 'data-sidebar-state="disabled"' in html
    assert has_element(html, "details", "topbar-menu")
    menu = _hrefs(html, "topbar-menu-panel")
    bar = _hrefs(html, "topbar-nav-auto")
    assert bar and menu == bar


def test_the_menu_shows_only_where_the_sidebar_is_disabled() -> None:
    """The Menu is in every top bar; CSS shows it below 1280px only on a page whose
    body says the sidebar is disabled (the setting, a view, or the block)."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "static/smallstack/css/theme.css").read_text()
    start = css.index("--- Topbar Menu:")
    block = re.search(r"@media \(max-width: 1279px\) \{(.*?)\n\}", css[start:], re.S)
    assert block
    body = block.group(1)
    assert re.search(r'body\[data-sidebar-state="disabled"\] \.topbar-menu\s*\{\s*display: block;', body), body
    hide_nav = (
        r'body\[data-sidebar-state="disabled"\] \.topbar:has\(\.topbar-menu\) \.topbar-nav-auto'
        r"\s*\{\s*display: none !important;"
    )
    assert re.search(hide_nav, body), body


def test_groups_in_the_menu_need_no_script(settings, monkeypatch) -> None:
    """G8-3: in the Menu a group (Dashboards, Resources, Admin) was the bar's
    script-driven button, so with JavaScript off its links were unreachable.
    In the Menu a group is a label over its links, always open; the bar keeps
    its dropdown buttons."""
    from apps.smallstack.navigation import nav

    # Its own group, not the stock Dashboards/Resources/Admin a project may change.
    monkeypatch.setattr(nav, "_items", list(nav._items))
    nav.register(section="topbar", label="Field ops", url_name="public_status", order=900)
    nav.register(section="topbar", label="Crews", url_name="public_status", parent="Field ops")
    settings.SMALLSTACK_SIDEBAR_ENABLED = False
    client = Client(SERVER_NAME="localhost")
    client.force_login(get_user_model().objects.create_superuser("c3_grp", "grp@x.test", "x"))
    html = client.get("/smallstack/help/").content.decode()
    menu = element(html, "nav", "topbar-menu-panel")
    bar = element(html, "nav", "topbar-nav-auto")
    assert "<button" not in menu and "has-submenu" not in menu
    labels = re.findall(r'<span class="topbar-menu-group-label" id="([^"]+)">([^<]+)</span>', menu)
    assert {"Field ops", "Resources", "Admin"} <= {label.strip() for _, label in labels}
    for label_id, _ in labels:
        assert f'aria-labelledby="{label_id}"' in menu
    assert re.search(r"<button[^>]*>\s*Field ops\b", bar) and "has-submenu" in bar
