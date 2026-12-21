"""The dashboard header's ⋯ menu stays on screen, and a text card's lists show their
markers, in a real browser (main-review C1-14 G2-1, C1-15 G2-4).

A browser test (marker ``ui``): opt-in with ``make ui-test``. The ≤640px rule
anchored the menu at its toggle's left edge, assuming ⋯ starts its row: true for
an editor (Edit layout follows it), not for a viewer, whose ⋯ ends the row, so
at 391-475 px the viewer's menu ran past the right edge."""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

User = get_user_model()
WIDTHS = (320, 360, 390, 430, 475, 500, 640, 641, 768, 1280)
NOTE = "- apple\n- pear\n\n1. one\n2. two\n\n```\nmake run\n```"


@pytest.fixture
def pages(live_server, monkeypatch):
    """``open(role, width)`` → a page on a shared dashboard, as its viewer or its editor."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    Dashboard(
        name="A shared dashboard with a long name",
        slug="menu-ui",
        layout=[{"id": "n", "type": "text", "options": {"markdown": NOTE}, "x": 0, "y": 0, "w": 4, "h": 3}],
    ).save()
    sessions = {}
    for role, staff in (("viewer", False), ("editor", True)):
        client = Client()
        client.force_login(User.objects.create_user(f"menu-{role}", password="x", is_staff=staff))
        sessions[role] = client.cookies["sessionid"].value
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        opened = []

        def open_(role, width):
            context = browser.new_context(viewport={"width": width, "height": 800})
            context.add_init_script(COUNT_REQUESTS)
            context.add_cookies([{"name": "sessionid", "value": sessions[role], "url": live_server.url}])
            page = context.new_page()
            page.goto(f"{live_server.url}/smallstack/dashboards/d/menu-ui/")
            quiet = Quiet(page, busy=".dash-cell-loading")
            quiet.settle()
            opened.append((context, quiet))
            return page

        try:
            yield open_
        finally:
            for context, quiet in opened:
                quiet.settle()
                context.close()
            browser.close()


@pytest.mark.parametrize("role", ["viewer", "editor"])
def test_the_header_menu_opens_inside_the_screen_at_every_width(pages, role):
    for width in WIDTHS:
        page = pages(role, width)
        page.click(".dash-more-toggle")
        page.wait_for_selector(".dash-header-menu", state="visible")
        # The menu is placed on the details' toggle event, which is queued: wait (briefly) for
        # it to be inside the screen, then report where it is either way.
        inside = "() => { const r = document.querySelector('.dash-header-menu').getBoundingClientRect();"
        inside += " return r.left >= 0 && r.right <= document.documentElement.clientWidth; }"
        try:
            page.wait_for_function(inside, timeout=2000)
        except sync_api.TimeoutError:
            pass
        left, right = page.eval_on_selector(
            ".dash-header-menu", "e => { const r = e.getBoundingClientRect(); return [r.left, r.right]; }"
        )
        assert left >= 0 and right <= width, f"{role} at {width}px: menu spans {left:.0f}-{right:.0f}"


def test_a_text_cards_lists_show_their_markers(pages):
    page = pages("viewer", 1280)
    for kind in ("ul", "ol"):
        style = page.eval_on_selector(
            f".dash-text {kind}",
            "e => { const s = getComputedStyle(e); return [s.listStyleType, parseFloat(s.paddingLeft)]; }",
        )
        assert style[0] != "none" and style[1] > 0, f"{kind}: {style}"
        # The marker sits inside the card, not clipped at its left edge.
        li_left = page.eval_on_selector(f".dash-text {kind} > li", "e => e.getBoundingClientRect().left")
        box_left = page.eval_on_selector(".dash-text", "e => e.getBoundingClientRect().left")
        assert li_left - box_left >= 16
    # A fenced block is a box, not bare monospace.
    pad, bg = page.eval_on_selector(
        ".dash-text pre",
        "e => { const s = getComputedStyle(e); return [parseFloat(s.paddingLeft), s.backgroundColor]; }",
    )
    assert pad > 0 and bg not in ("rgba(0, 0, 0, 0)", "transparent")
