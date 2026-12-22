"""Below 1280px the topbar nav gives way to the sidebar, so the sidebar must carry
every link the topbar nav renders, for every role (main-review T1-6, D24).

The topbar nav and the sidebar both iterate ``nav_items`` (the nav registry,
resolved per request with each item's auth/staff/visible rules), but the
sidebar used to skip the ``topbar`` section and rendered a parent with its own
page (Activity) as a bare toggle, so those links weren't reachable there.
"""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.tests.html_support import element

pytestmark = pytest.mark.django_db


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str, bool]] = []
        self._open: list | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            a = dict(attrs)
            self._open = [a.get("href", ""), "", "active" in (a.get("class") or "").split()]

    def handle_data(self, data):
        if self._open is not None:
            self._open[1] += data

    def handle_endtag(self, tag):
        if tag == "a" and self._open is not None:
            href, text, active = self._open
            self.links.append((href, " ".join(unescape(text).split()), active))
            self._open = None


def _links(html: str, tag: str, cls: str) -> list[tuple[str, str, bool]]:
    parser = _Links()
    parser.feed(element(html, tag, cls))
    return parser.links


def _page(role: str, path: str = "/smallstack/help/") -> str:
    client = Client(SERVER_NAME="localhost")
    if role != "anon":
        flags = {"super": {"is_staff": True, "is_superuser": True}, "staff": {"is_staff": True}, "user": {}}[role]
        user = get_user_model().objects.create_user(f"c3_nav_{role}", f"{role}@example.test", "x", **flags)
        client.force_login(user)
    response = client.get(path)
    assert response.status_code == 200
    return response.content.decode()


def _check(html: str) -> list:
    topbar = _links(html, "nav", "topbar-nav-auto")
    sidebar = _links(html, "aside", "sidebar")
    assert topbar, "the topbar nav rendered no links"
    return [link for link in topbar if link not in sidebar]


@pytest.mark.parametrize("role", ["super", "staff", "user", "anon"])
@pytest.mark.parametrize("path", ["/smallstack/help/", "/smallstack/activity/"])
def test_the_sidebar_has_every_topbar_link_with_its_active_state(role, path) -> None:
    if path == "/smallstack/activity/" and role in ("user", "anon"):
        path = "/smallstack/help/smallstack/"
    missing = _check(_page(role, path))
    assert not missing, f"in the topbar nav but not the sidebar ({role}, {path}): {missing}"


def test_a_registered_topbar_section_is_in_the_sidebar_too(monkeypatch) -> None:
    from apps.smallstack.navigation import nav

    monkeypatch.setattr(nav, "_items", list(nav._items))
    nav.register(section="topbar", label="Status page", url_name="public_status", order=0)
    nav.register(section="topbar", label="Staff corner", url_name="smallstack_dashboard", staff_required=True, order=1)
    for role in ("super", "user"):
        html = _page(role)
        topbar = _links(html, "nav", "topbar-nav-auto")
        assert ("/status/", "Status page", False) in topbar
        assert (("/smallstack/", "Staff corner", False) in topbar) is (role == "super")
        assert not _check(html), role
        # The copies are marked, so the CSS shows them only while the topbar nav is hidden.
        assert re.search(r'<li class="nav-item nav-topbar-item">\s*<a href="/status/"', html), role


def test_a_parents_own_page_is_highlighted_once() -> None:
    """On /smallstack/activity/ the submenu's Activity link is the current page;
    the Activity toggle above it used to be highlighted as well."""
    sidebar = element(_page("super", "/smallstack/activity/"), "aside", "sidebar")
    chunks = sidebar.split('<li class="nav-group')[1:]
    groups = [g for g in chunks if "<span>Activity</span>" in g.split("</button>")[0]]
    assert len(groups) == 1, "no Activity group in the sidebar"
    group = groups[0]
    assert group.split('"')[0].split() == ["open"]
    toggle = re.search(r'<button class="([^"]*)"', group).group(1).split()
    assert "nav-parent" in toggle and "active" not in toggle
    assert re.findall(r'<a href="([^"]*)" class="nav-link nav-child active"', group) == ["/smallstack/activity/"]
