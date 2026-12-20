"""The current page's nav link says so to screen readers (main-review G6-6).

Every navigation link marked ``active`` (the topbar nav, its menus, the
sidebar, the apps grid, the public header and its Menu) carries
``aria-current="page"``, and no other link does.

These read pages SmallStack owns. The public header is ``website/base.html``,
which a project owns, so its check is in ``apps/website/tests``.
"""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

pytestmark = pytest.mark.django_db

_A = re.compile(r"<a\b[^>]*>", re.S)


def _client(role: str) -> Client:
    client = Client(SERVER_NAME="localhost")
    if role == "super":
        client.force_login(get_user_model().objects.create_superuser("c3_ac", "ac@x.test", "x"))
    return client


@pytest.mark.parametrize(
    ("role", "path"),
    [("super", "/smallstack/activity/"), ("super", "/smallstack/help/"), ("anon", "/smallstack/help/")],
)
def test_active_nav_links_carry_aria_current(role, path) -> None:
    html = _client(role).get(path).content.decode()
    active, current = [], []
    for tag in _A.findall(html):
        cls = re.search(r'class="([^"]*)"', tag)
        classes = cls.group(1).split() if cls else []
        nav = any(c in classes for c in ("nav-link", "topbar-nav-link", "topbar-submenu-link", "apps-grid-item"))
        if nav and "active" in classes:
            active.append(tag)
        if 'aria-current="page"' in tag:
            current.append(tag)
    assert active, f"no active nav link on {path}"
    assert active == current, (active, current)
