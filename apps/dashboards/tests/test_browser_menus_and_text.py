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
DS = "smallstack_requests"
NOTE = "- apple\n- pear\n\n1. one\n2. two\n\n```\nmake run\n```"


@pytest.fixture
def pages(live_server, monkeypatch):
    """``open(role, width)`` → a page on a shared dashboard, as its viewer or its editor."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    Dashboard(
        name="A shared dashboard with a long name",
        slug="menu-ui",
        layout=[
            {"id": "n", "type": "text", "options": {"markdown": NOTE}, "x": 0, "y": 0, "w": 4, "h": 3},
            # Cards that reflow as the screen narrows (G4-1 saw the header move after the resize).
            {"id": "m", "type": "metric", "dataset": DS, "agg": "count", "x": 4, "y": 0, "w": 3, "h": 2},
            {"id": "g", "type": "metric_group", "dataset": DS, "agg": "count", "title": "By method",
             "options": {"dimension": "method"}, "x": 7, "y": 0, "w": 4, "h": 3},
            {"id": "t", "type": "table", "dataset": DS, "agg": "count", "x": 0, "y": 3, "w": 6, "h": 3},
        ],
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
        _assert_menu_on_screen(page, f"{role} at {width}px")


#: Resolves once the ⋯ toggle has kept its place for 20 frames (at most 3 s): the page has
#: finished reflowing (the grid relays its cards after a resize, moving the header for
#: ~300 ms). Polling for "inside" instead passed on a frame mid-reflow (G4-1).
SETTLED = """() => new Promise(done => {
    const t = document.querySelector('.dash-more-toggle'), t0 = performance.now();
    let last = null, still = 0;
    const step = () => {
        const x = Math.round(t.getBoundingClientRect().left);
        still = x === last ? still + 1 : 0;
        last = x;
        if (still >= 20 || performance.now() - t0 > 3000) done(); else requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
})"""


def _assert_menu_on_screen(page, where):
    """Once the page has stopped moving, the open menu is inside the screen."""
    page.evaluate(SETTLED)
    left, right, room = page.eval_on_selector(
        ".dash-header-menu",
        "e => { const r = e.getBoundingClientRect(); return [r.left, r.right, document.documentElement.clientWidth]; }",
    )
    assert left >= 0 and right <= room, f"{where}: menu spans {left:.0f}-{right:.0f} on {room}px"


@pytest.mark.parametrize("role", ["viewer", "editor"])
@pytest.mark.parametrize(
    "before, after",
    [((844, 390), (390, 844)), ((1280, 900), (390, 844)), ((1280, 900), (400, 900)), ((800, 900), (360, 800))],
)
def test_a_menu_left_open_through_a_resize_stays_on_screen(pages, role, before, after):
    """A phone turned from landscape to portrait, a window narrowed: the open menu is
    placed again once the page has reflowed, not only at the resize event (main-review
    C1-17, G4-1)."""
    page = pages(role, before[0])
    page.set_viewport_size({"width": before[0], "height": before[1]})
    page.click(".dash-more-toggle")
    page.wait_for_selector(".dash-header-menu", state="visible")
    _assert_menu_on_screen(page, f"{role} at {before[0]}px")
    page.set_viewport_size({"width": after[0], "height": after[1]})
    assert page.eval_on_selector("[data-dash-more]", "e => e.open")
    _assert_menu_on_screen(page, f"{role} resized {before[0]}->{after[0]}px")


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
