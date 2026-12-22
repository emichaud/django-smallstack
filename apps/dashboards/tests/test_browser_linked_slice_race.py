"""The latest slice wins over a listening card's own load, in a real browser (G5-1).

Opt-in (``make ui-test``). A card listening on a channel redraws with the
clicked slice (``cards.js`` ``redraw()``), but its own request (its first load,
a period switch, a refresh tick) may still be on its way. When that unnarrowed
response landed after the narrowed one, the card showed every row under the
chip "Showing POST". Here the table's own first load is held until the slice's
redraw has drawn, then let through; the table must keep the POST rows."""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.activity.models import RequestLog
from apps.dashboards.models import Dashboard
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

SLUG = "slice-race-ui"
SRC = {"dataset": "smallstack_requests", "filter_tree": {}, "agg": "count", "measure": "", "period_field": "timestamp"}
PIE = {"id": "p", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "By method",
       "options": {"dimension": "method", "publish": "verb"}}
TABLE = {"id": "t", "type": "table", **SRC, "x": 4, "y": 0, "w": 8, "h": 5, "title": "Requests",
         "options": {"listen": {"channel": "verb"}}}

SLICES = '.dash-cell[data-cell-id="p"] [hx-get*="narrow="]'
TABLE_TEXT = "() => document.querySelector('.dash-cell[data-cell-id=\"t\"] .dash-cell-body').innerText"


def test_a_listeners_own_load_landing_after_the_slice_doesnt_undo_it(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_user("slice-race", password="x", is_staff=True))
    session = client.cookies["sessionid"].value
    for method, n in (("GET", 5), ("POST", 2)):
        for i in range(n):
            path = f"/race-{method.lower()}-{i}/"
            RequestLog.objects.create(path=path, method=method, status_code=200, response_time_ms=5)
    Dashboard(name="Slice race", slug=SLUG, layout=[PIE, TABLE]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        held = []

        def hold_unnarrowed(route):
            if "narrow=" in route.request.url:
                route.continue_()
            else:
                held.append(route)  # the table's own first load waits here

        page.route("**/cells/t/**", hold_unnarrowed)
        quiet = Quiet(page, busy=".dash-cell[data-cell-id=\"p\"] .dash-cell-loading")
        try:
            page.goto(f"{live_server.url}/smallstack/dashboards/d/{SLUG}/")
            page.wait_for_function(f"() => document.querySelector('{SLICES}')")
            for _ in range(100):  # the table's request reaches the route soon after the pie's
                if held:
                    break
                page.wait_for_timeout(50)
            assert len(held) == 1
            page.evaluate(
                f"() => [...document.querySelectorAll('{SLICES}')]"
                ".find(el => (el.getAttribute('aria-label') || '').startsWith('POST')).click()"
            )
            page.wait_for_function(f"() => ({TABLE_TEXT})().includes('/race-post-')")
            assert page.inner_text('.dash-cell[data-cell-id="t"] .dash-slice-text') == "Showing POST"
            held.pop().continue_()  # now the unnarrowed response lands, after the slice's
            page.wait_for_function("() => (window.__inflight || 0) === 0")
            quiet.settle()
            text = page.evaluate(TABLE_TEXT)
            assert "/race-post-" in text and "/race-get-" not in text, text
            assert page.inner_text('.dash-cell[data-cell-id="t"] .dash-slice-text') == "Showing POST"
            assert errors == []
        finally:
            for route in held:
                route.continue_()
            quiet.stop()
            context.close()
            browser.close()
