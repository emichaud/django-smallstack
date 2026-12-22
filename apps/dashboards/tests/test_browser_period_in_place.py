"""Changing the period in place reloads every card with it, in a real browser (G4-1).

Opt-in (``make ui-test``). The period bar's links, its "More…" select and the
browser's Back re-point each card at the new period without reloading the page:
dashboard.js clones each card's body with the new ``?period=`` and starts it.
Since the cards wait for ``dash-start`` (PX-4) rather than ``load``, a clone that
was only processed sat there with the old period's number under the new period's
label. Here each switch is read back from the cards themselves: the number, and
the period every card's last request asked for."""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.entries import record_entry
from apps.dashboards.models import SOURCE_MANUAL, Dashboard, Metric
from apps.datasets.dateranges import site_today
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

# Each card's last request, by its id: what the page asked the server for.
LAST_ASKED = """() => {
    const out = {};
    for (const e of performance.getEntriesByType('resource')) {
        const m = e.name.match(/\\/cells\\/([^/]+)\\/\\?(.*)$/);
        if (m) out[m[1]] = new URLSearchParams(m[2]).get('period');
    }
    return out;
}"""


def _values(page):
    return page.evaluate(
        "() => Object.fromEntries([...document.querySelectorAll('.dash-cell')].map(c =>"
        " [c.dataset.cellId, (c.querySelector('.stat-card-value') || {textContent: ''}).textContent.trim()]))"
    )


@pytest.mark.parametrize("refresh", [None, 300])
def test_every_way_of_switching_the_period_reloads_the_cards(live_server, monkeypatch, refresh):
    """The link, the select and Back, with and without auto-refresh (whose
    ``every Ns`` trigger the clones keep)."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    admin = get_user_model().objects.create_superuser("period-ui", password="x")
    client = Client()
    client.force_login(admin)
    session = client.cookies["sessionid"].value
    # A value entered by hand reads as the latest in the period: 5 today, 42 yesterday.
    for key in ("sales_ui", "visits_ui"):
        metric = Metric.objects.create(name=key, key=key, source=SOURCE_MANUAL, created_by=admin)
        record_entry(metric, site_today(), Decimal(5 if key == "sales_ui" else 6), "t", by=admin)
        record_entry(metric, site_today() - timedelta(days=1), Decimal(42 if key == "sales_ui" else 43), "y", by=admin)
    Dashboard(
        name="Periods",
        slug="period-ui",
        refresh_seconds=refresh,
        layout=[
            {"id": "s", "type": "metric", "metric": "sales_ui", "x": 0, "y": 0, "w": 3, "h": 2},
            {"id": "v", "type": "metric", "metric": "visits_ui", "x": 3, "y": 0, "w": 3, "h": 2},
        ],
    ).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{live_server.url}/smallstack/dashboards/d/period-ui/?period=today")
        quiet = Quiet(page, busy=".dash-cell-loading")
        try:
            quiet.settle()
            assert _values(page) == {"s": "5", "v": "6"}

            def switched(expected, period):
                page.wait_for_function(
                    "([want]) => [...document.querySelectorAll('.dash-cell')].every(c =>"
                    " (c.querySelector('.stat-card-value') || {}).textContent?.trim() === want[c.dataset.cellId])",
                    arg=[expected],
                    timeout=5000,
                )
                quiet.settle()
                assert _values(page) == expected
                assert page.evaluate(LAST_ASKED) == {"s": period, "v": period}
                assert page.evaluate("() => new URLSearchParams(location.search).get('period')") == period

            page.select_option("#dash-period-select", "yesterday")  # the "More…" select
            switched({"s": "42", "v": "43"}, "yesterday")
            page.click('.dash-toolbar a.md-period[href="?period=today"]')  # a period link
            switched({"s": "5", "v": "6"}, "today")
            page.go_back()  # popstate: back to yesterday
            switched({"s": "42", "v": "43"}, "yesterday")
            page.go_forward()
            switched({"s": "5", "v": "6"}, "today")
            assert errors == []
        finally:
            quiet.stop()
            context.close()
            browser.close()
