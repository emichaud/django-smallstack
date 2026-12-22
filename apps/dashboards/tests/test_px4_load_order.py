"""What /smallstack/ asks for before its first paint (page-experience PX-4).

A phone's simulated LCP counts every request that starts before the heading
paints. Two of them didn't need to: the cards' own HTML (seventeen requests on
the staff home, started by htmx at load) and the omnibar overlay's stylesheet
(render-blocking on every page, for an overlay that is hidden until Ctrl+K).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

NOTE = {"id": "n1", "type": "text", "options": {"markdown": "hello"}, "x": 0, "y": 0, "w": 3, "h": 2}
SEARCH_CSS = Path(__file__).resolve().parents[2] / "search/static/search/css"


def test_the_cards_wait_for_the_first_paint(admin_client) -> None:
    """dashboard.js triggers "dash-start" after the first frame; htmx's "load" fired at once."""
    Dashboard(name="Order", slug="px4-order", layout=[NOTE]).save()
    html = admin_client.get("/smallstack/dashboards/d/px4-order/", SERVER_NAME="localhost").content.decode()
    body = html.split('class="dash-cell-body"', 1)[1].split(">", 1)[0]
    assert 'hx-trigger="dash-start, dash-refresh' in body, body
    assert 'hx-trigger="load' not in html.split('id="dash-grid"', 1)[1]


def test_the_omnibar_overlay_css_isnt_render_blocking(admin_client) -> None:
    html = admin_client.get("/smallstack/", SERVER_NAME="localhost").content.decode()
    head = html.split("</head>", 1)[0]
    assert 'href="/static/search/css/search.css"' in head  # the trigger, in the topbar
    assert "omnibar.css" not in head
    assert 'data-css="/static/search/css/omnibar.css"' in html  # omnibar.js loads it after the page


def test_the_blocking_sheet_holds_only_the_trigger() -> None:
    blocking = (SEARCH_CSS / "search.css").read_text(encoding="utf-8")
    assert ".omnibar-trigger" in blocking and ".omnibar-overlay[hidden]" in blocking
    for overlay_rule in (".omnibar-modal", ".omnibar-results", ".omnibar-row", "@keyframes"):
        assert overlay_rule not in blocking, overlay_rule
    assert ".omnibar-modal" in (SEARCH_CSS / "omnibar.css").read_text(encoding="utf-8")


def test_the_dashboard_page_leaves_out_the_admin_form_styles(admin_client) -> None:
    """A viewed dashboard draws no form; the card editor brings them back (EDITOR_MEDIA "base_css")."""
    import json
    import re

    html = admin_client.get("/smallstack/", SERVER_NAME="localhost").content.decode()
    assert "admin/css/forms.css" not in html.split("</head>", 1)[0]
    media = json.loads(
        re.search(r'<script id="dash-card-media" type="application/json">(.*?)</script>', html, re.S).group(1)
    )
    assert media["base_css"] == ["/static/admin/css/forms.css"]
    other = admin_client.get("/smallstack/dashboards/", SERVER_NAME="localhost").content.decode()
    assert 'href="/static/admin/css/forms.css"' in other.split("</head>", 1)[0]  # every other page keeps them
