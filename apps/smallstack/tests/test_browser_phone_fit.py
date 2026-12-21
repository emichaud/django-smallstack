"""The API and MCP admin pages fit a 360px phone, in a real browser (page experience).

Opt-in (``make ui-test``). Their section tabs were a bespoke flex row: four tabs
with counts made /smallstack/api/ 413px wide at 360, and the whole page,
topbar and cookie banner included, scrolled sideways (the page-experience
battery's ``mobile.fits-360``). In a ``.tab-bar`` the tabs scroll on their own
(test_tab_bars.py holds the markup)."""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("path", ["/smallstack/api/", "/smallstack/mcp/"])
def test_the_admin_page_fits_a_phone(live_server, monkeypatch, path):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_superuser("fit-ui", password="x"))
    session = client.cookies["sessionid"].value
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True, device_scale_factor=2
        )
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        page.goto(f"{live_server.url}{path}")
        quiet = Quiet(page)
        quiet.settle()
        try:
            width = page.evaluate(
                "() => Math.max(document.scrollingElement.scrollWidth, window.innerWidth)"
            )
            tabs = page.evaluate("() => document.querySelectorAll('.tab-bar .tab-btn').length")
            assert width <= 360, f"{path} is {width}px wide at 360"
            assert tabs >= 3  # the tabs are there, in their own scroll box
        finally:
            quiet.settle()
            context.close()
            browser.close()
