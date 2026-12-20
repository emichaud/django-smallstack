"""The public header's Menu carries the same links as its bar (main-review D38),
and its current link says so to screen readers (G6-6).

The header is rendered from ``website/base.html`` directly, not read off ``/``:
a project's home page may be its own view, or a redirect.
"""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser

from apps.smallstack.tests.html_support import element, has_element, start_tag

pytestmark = pytest.mark.django_db


def _hrefs(html: str, cls: str) -> list[str]:
    return re.findall(r'<a href="([^"]+)"', element(html, "nav", cls))


def _render_public(role: str, path: str = "/") -> str:
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.template import engines
    from django.test import RequestFactory

    request = RequestFactory().get(path, SERVER_NAME="localhost")
    SessionMiddleware(lambda r: None).process_request(request)
    if role == "anon":
        request.user = AnonymousUser()
    else:
        flags = {"is_staff": True, "is_superuser": True} if role == "super" else {}
        request.user = get_user_model().objects.create_user(f"c3_pub_{role}", f"{role}@x.test", "x", **flags)
    template = engines["django"].from_string('{% extends "website/base.html" %}{% block content %}x{% endblock %}')
    return template.render({}, request)


@pytest.mark.parametrize("role", ["anon", "user", "super"])
def test_the_menu_has_the_bars_links(role) -> None:
    html = _render_public(role)
    assert has_element(html, "details", "topbar-menu")
    toggle = start_tag(html, "summary", "topbar-menu-toggle")
    assert toggle and 'aria-label="Menu"' in toggle.group(0)
    menu = _hrefs(html, "topbar-menu-panel")
    bar = _hrefs(html, "topbar-nav-auto")
    assert bar and menu == bar


@pytest.mark.parametrize("role", ["anon", "super"])
def test_the_headers_current_link_carries_aria_current(role) -> None:
    html = _render_public(role)
    links = re.findall(r"<a\b[^>]*>", element(html, "nav", "topbar-nav-auto"), re.S)
    active = [a for a in links if re.search(r'class="[^"]*\bactive\b', a)]
    current = [a for a in links if 'aria-current="page"' in a]
    assert active and active == current, (active, current)
