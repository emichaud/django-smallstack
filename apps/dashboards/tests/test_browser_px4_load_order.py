"""The cards' requests start after the first paint, and the omnibar is styled when it opens (PX-4).

Opt-in (``make ui-test``). test_px4_load_order.py holds the markup; here, in a
real browser: no card's request starts before the first contentful paint, every
card still draws, and the omnibar overlay, whose stylesheet now loads after the
page, opens styled."""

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

CARDS = [
    {
        "id": f"n{i}",
        "type": "text",
        "options": {"markdown": f"note {i}"},
        "x": (i % 4) * 3,
        "y": (i // 4) * 2,
        "w": 3,
        "h": 2,
    }
    for i in range(8)
]


def test_the_cards_load_after_the_first_paint_and_the_omnibar_opens_styled(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_user("px4-order-ui", password="x", is_staff=True))
    session = client.cookies["sessionid"].value
    Dashboard(name="Order", slug="px4-order-ui", layout=CARDS).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{live_server.url}/smallstack/dashboards/d/px4-order-ui/")
        quiet = Quiet(page, busy=".dash-cell-loading")
        quiet.settle()
        try:
            timing = page.evaluate(
                """() => {
                    const fcp = performance.getEntriesByName('first-contentful-paint')[0];
                    const cells = performance.getEntriesByType('resource').filter(e => /\\/cells\\//.test(e.name));
                    return {fcp: fcp ? fcp.startTime : null, first: Math.min(...cells.map(e => e.startTime)),
                            n: cells.length, drawn: document.querySelectorAll('.dash-cell-body .dash-text').length};
                }"""
            )
            assert timing["n"] == 8 and timing["drawn"] == 8, timing
            assert timing["fcp"] is not None and timing["first"] >= timing["fcp"], timing
            page.wait_for_function("() => !!document.querySelector('link[href$=\"search/css/omnibar.css\"]')")
            page.click(".omnibar-trigger")
            page.wait_for_selector("#search-omnibar:not([hidden])")
            shown = page.evaluate(
                "() => { const s = getComputedStyle(document.getElementById('search-omnibar'));"
                " return [s.position, s.display]; }"
            )
            assert shown == ["fixed", "flex"], shown
            page.keyboard.press("Escape")
            assert errors == []
        finally:
            quiet.stop()
            context.close()
            browser.close()
