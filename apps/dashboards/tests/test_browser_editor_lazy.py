"""The card editor arrives when it opens, and works, in a real browser (page-experience PX-4).

Opt-in (``make ui-test``). The component builder and the filter-tree editor are
no longer on the dashboard page (test_editor_media_lazy.py); dashboard.js loads
them from ``#dash-card-media`` when the editor first opens. Here: nothing of
theirs ran with the page, and a dataset card's Edit card dialog draws its
filter tree all the same."""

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

CARD = {
    "id": "d1", "type": "metric", "dataset": "smallstack_requests", "agg": "count", "period_field": "timestamp",
    "filter_tree": {"field": "status_code", "op": ">=", "value": 400}, "x": 0, "y": 0, "w": 3, "h": 2,
}


def test_the_edit_card_dialog_loads_the_builder_and_draws_the_filter(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_user("lazy-ui", password="x", is_staff=True))
    session = client.cookies["sessionid"].value
    Dashboard(name="Lazy", slug="lazy-ui", layout=[CARD]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{live_server.url}/smallstack/dashboards/d/lazy-ui/")
        quiet = Quiet(page, busy=".dash-cell-loading")
        quiet.settle()
        try:
            before = page.evaluate(
                "() => [typeof window.SmallStackFilterTree,"
                " typeof (window.SmallStackDashboards || {}).startComponentBuilder]"
            )
            assert before == ["undefined", "undefined"], before
            page.click('[data-cell-menu="d1"]')
            page.click('#dash-card-menu [data-card-action="edit"]')
            page.wait_for_selector("#dash-card-dialog #cb-form")
            page.wait_for_function("() => (document.querySelector('#cb-tree') || {children: []}).children.length > 0")
            quiet.settle()
            assert page.evaluate("() => typeof window.SmallStackFilterTree") == "object"
            assert errors == []
        finally:
            quiet.settle()
            context.close()
            browser.close()
