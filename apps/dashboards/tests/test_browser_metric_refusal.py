"""A refused correction says why where the person lands, on a phone (G2-6).

Opt-in (``make ui-test``). Moving a hand-entered value onto a date that already
has one is refused, and the page comes back at the correction form
(``#me-value``) with what was typed. The reason was only the page's message at
the top, about 590px above the form at 360px: out of view. It is now said on the
form too, and takes focus."""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.entries import record_entry
from apps.dashboards.models import SOURCE_MANUAL, Metric
from apps.datasets.dateranges import site_today
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]


def test_the_reason_is_in_view_and_focused_at_360(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    admin = get_user_model().objects.create_superuser("refused-ui", password="x")
    client = Client()
    client.force_login(admin)
    session = client.cookies["sessionid"].value
    metric = Metric.objects.create(name="Users", key="refused_ui", source=SOURCE_MANUAL, created_by=admin)
    opened, taken = site_today() - timedelta(days=10), site_today() - timedelta(days=9)
    record_entry(metric, opened, Decimal(10), "seed", by=admin)
    record_entry(metric, taken, Decimal(20), "other", by=admin)
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True, device_scale_factor=2
        )
        context.add_init_script(COUNT_REQUESTS)
        context.add_init_script("localStorage.setItem('cookie_consent', 'accepted')")
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        quiet = Quiet(page)
        try:
            page.goto(f"{live_server.url}{metric.get_absolute_url()}?edit={opened.isoformat()}#me-value")
            quiet.settle()
            page.fill("#me-date", taken.isoformat())
            page.fill("#me-value", "22")
            with page.expect_navigation():
                page.click(".me-form [type=submit]")
            quiet.settle()
            page.wait_for_function("() => document.activeElement && document.activeElement.id === 'me-refused'")
            # The page scrolls smoothly: wait (bounded) for the reason to arrive below the topbar.
            page.wait_for_function(
                "() => { const r = document.getElementById('me-refused').getBoundingClientRect();"
                " const bar = document.querySelector('.topbar').getBoundingClientRect();"
                " return r.top >= bar.bottom - 1 && r.bottom <= innerHeight; }",
                timeout=5000,
            )
            got = page.evaluate(
                """() => {
                    const r = document.getElementById('me-refused');
                    const box = r.getBoundingClientRect();
                    const bar = document.querySelector('.topbar').getBoundingClientRect();
                    return {text: r.innerText, top: box.top, bottom: box.bottom, under: bar.bottom, h: innerHeight,
                            value: document.getElementById('me-value').value};
                }"""
            )
            assert "already has a value (20)" in got["text"], got
            assert got["top"] >= got["under"] - 1 and got["bottom"] <= got["h"], f"the reason is out of view: {got}"
            assert got["value"] == "22"  # what was typed came back
        finally:
            quiet.stop()
            context.close()
            browser.close()
