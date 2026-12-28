"""``{% series_chart %}``'s hidden table takes no width on a phone, in a real browser
(evaluation 56 round 2, H2-4).

Opt-in (``make ui-test``). The table was ``.sr-only`` itself, but a table is as
wide as its content whatever width it is given, so a long x label put its right
edge at 391-503 px and the 360 px page scrolled sideways. The class is now on a
wrapper div, whose ``overflow: hidden`` keeps the table out of the layout."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from django.template import Context, Template

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui]

CSS = Path(__file__).resolve().parents[2] / "smallstack" / "static" / "smallstack" / "css" / "core.css"
LONG = "/smallstack/dashboards/api/metrics/value/with/a/long/unbroken/path/segment/"


@pytest.mark.parametrize("label", ["Requests by path", "Requests_by_path_" * 6])
def test_a_long_label_doesnt_widen_a_360px_page(label):
    chart = Template("{% load dashboard_tags %}{% series_chart points label=label kind='bar' %}").render(
        Context({"points": [(LONG, 120), ("/smallstack/api/blog/posts/", 80)], "label": label})
    )
    page_html = (
        f"<!doctype html><html><head><meta name=viewport content='width=device-width'>"
        f"<style>{CSS.read_text(encoding='utf-8')}</style></head>"
        f"<body style='margin:0'><div style='padding:16px'><div class='card' style='min-width:0'>{chart}"
        f"</div></div></body></html>"
    )
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 360, "height": 800})
            page.set_content(page_html)
            widths = page.evaluate("() => [document.documentElement.scrollWidth, document.body.scrollWidth]")
            assert widths[0] <= 360 and widths[1] <= 360, widths
            assert page.locator(".sr-only table caption").count() == 1
            # Still announced: the table is in the accessibility tree with every row.
            assert page.locator(".sr-only table tbody tr").count() == 2
        finally:
            browser.close()
