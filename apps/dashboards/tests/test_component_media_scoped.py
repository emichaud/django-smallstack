"""A page loads only the files of the card types it shows (page-experience PX-4).

``{% component_media %}`` used to write every registered type's stylesheets and
scripts on every dashboard: render-blocking CSS for cards the page never draws.
With cells it writes only theirs; a page that can edit loads the rest when the
editor opens, from ``#dash-card-media``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.template import Context, Template

from apps.dashboards import components
from apps.dashboards.components import _TYPES, ComponentType, component_media, register_component_type
from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

User = get_user_model()
CSS = "t_scoped/css/scoped.css"
JS = "t_scoped/js/scoped.js"
NOTE = {"id": "n1", "type": "text", "options": {"markdown": "hello"}, "x": 0, "y": 0, "w": 3, "h": 2}


@pytest.fixture
def scoped_type() -> Iterator[None]:
    register_component_type(
        ComponentType(
            key="t_scoped",
            label="Scoped test card",
            template="dashboards/cells/text.html",
            build=lambda c, x: {},
            media={"css": [CSS], "js": [JS]},
        )
    )
    try:
        yield
    finally:
        _TYPES.pop("t_scoped", None)


def test_cells_bring_only_their_own_types_files(scoped_type: None) -> None:
    assert CSS not in component_media([NOTE])["css"]
    assert JS not in component_media([NOTE])["js"]
    shown = component_media([NOTE, {"id": "s1", "type": "t_scoped"}])
    assert CSS in shown["css"] and JS in shown["js"]
    # No cells: every type's files, for pages that can place any card.
    assert CSS in component_media()["css"]


def test_a_widget_cell_brings_its_widgets_files_or_all_when_unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    widgets = [
        ("w.one", SimpleNamespace(media={"css": ["w/one.css"]}), None),
        ("w.two", SimpleNamespace(media={"css": ["w/two.css"]}), None),
    ]
    monkeypatch.setattr(components, "available_widgets", lambda: widgets)
    assert component_media([NOTE])["css"].count("w/one.css") == 0
    named = component_media([{"type": "widget", "options": {"widget": "w.one"}}])["css"]
    assert "w/one.css" in named and "w/two.css" not in named
    # An embed's cells don't carry options: unsure which widget, so all of them.
    unnamed = component_media([{"type": "widget"}])["css"]
    assert "w/one.css" in unnamed and "w/two.css" in unnamed


def test_tag_takes_cells(scoped_type: None) -> None:
    html = Template("{% load dashboard_tags %}{% component_media cells %}").render(Context({"cells": [NOTE]}))
    assert "scoped.css" not in html
    assert 'src="/static/dashboards/js/cards.js" defer' in html  # always: it holds the card registry


def _page(client, user) -> str:
    Dashboard(name="Scoped", slug="scoped", layout=[NOTE]).save()
    client.force_login(user)
    resp = client.get("/smallstack/dashboards/d/scoped/")
    assert resp.status_code == 200
    return resp.content.decode()


def test_a_viewer_gets_only_the_pages_card_files(client, scoped_type: None) -> None:
    html = _page(client, User.objects.create_user("scoped-viewer", password="x"))
    assert "scoped.css" not in html and "scoped.js" not in html
    assert 'id="dash-card-media"' not in html


def test_an_editor_gets_the_rest_listed_for_when_the_editor_opens(client, scoped_type: None) -> None:
    html = _page(client, User.objects.create_user("scoped-staff", password="x", is_staff=True))
    assert '<link rel="stylesheet" href="/static/t_scoped/css/scoped.css">' not in html
    listed = re.search(r'<script id="dash-card-media" type="application/json">(.*?)</script>', html, re.S)
    assert listed is not None
    media = json.loads(listed.group(1))
    assert "/static/t_scoped/css/scoped.css" in media["css"]
    assert "/static/t_scoped/js/scoped.js" in media["js"]
