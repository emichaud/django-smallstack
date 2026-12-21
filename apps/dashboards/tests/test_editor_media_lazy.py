"""The card editor's files load when it opens, not with the dashboard (page-experience PX-4).

Someone who can edit a dashboard got the component builder and the filter-tree
editor (two scripts, ~40 KB, and a stylesheet) with every load of it, though
they are only used once the Edit card dialog, Add card or arranging opens. On a
phone they were part of what /smallstack/ downloads before its first paint
(mobile LCP 2.6-2.8 s against 2.5 s). They are listed in ``#dash-card-media``
instead, which dashboard.js loads when the editor first opens (scripts in
order: the builder draws its filter with the filter tree).
"""

from __future__ import annotations

import json
import re

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

User = get_user_model()
NOTE = {"id": "n1", "type": "text", "options": {"markdown": "hello"}, "x": 0, "y": 0, "w": 3, "h": 2}
EDITOR_FILES = ("datasets/css/filter-tree.css", "datasets/js/filter-tree.js", "dashboards/js/component-builder.js")


def _page(client, user) -> str:
    Dashboard(name="Lazy", slug="lazy-editor", layout=[NOTE]).save()
    client.force_login(user)
    resp = client.get("/smallstack/dashboards/d/lazy-editor/", SERVER_NAME="localhost")
    assert resp.status_code == 200
    return resp.content.decode()


def test_an_editor_gets_the_card_editor_listed_not_linked(client) -> None:
    html = _page(client, User.objects.create_user("lazy-staff", password="x", is_staff=True))
    for path in EDITOR_FILES:
        assert f'href="/static/{path}"' not in html and f'src="/static/{path}"' not in html, path
    listed = re.search(r'<script id="dash-card-media" type="application/json">(.*?)</script>', html, re.S)
    assert listed is not None
    media = json.loads(listed.group(1))
    assert "/static/datasets/css/filter-tree.css" in media["css"]
    js = media["js"]
    assert js[:2] == ["/static/datasets/js/filter-tree.js", "/static/dashboards/js/component-builder.js"], js


def test_the_admin_home_dashboard_too(admin_client) -> None:
    html = admin_client.get("/smallstack/", SERVER_NAME="localhost").content.decode()
    assert 'id="dash-card-media"' in html
    assert "component-builder" not in html.split('id="dash-card-media"')[0]
    assert '<script src="/static/dashboards/js/component-builder.js"' not in html


def test_the_component_builder_page_still_links_them(admin_client) -> None:
    html = admin_client.get("/smallstack/dashboards/components/new/", SERVER_NAME="localhost").content.decode()
    assert '<script src="/static/dashboards/js/component-builder.js" defer>' in html
    assert '<link rel="stylesheet" href="/static/datasets/css/filter-tree.css">' in html
