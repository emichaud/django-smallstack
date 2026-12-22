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


def test_a_failed_load_says_so_and_the_next_open_retries(live_server, monkeypatch):
    """G2-3: a lazy editor file that failed once (a flaky link, a deploy that
    renamed it) was cached as loaded: Edit card drew the builder's markup with
    nothing started, silently, until the page was reloaded."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_user("lazy-fail-ui", password="x", is_staff=True))
    session = client.cookies["sessionid"].value
    Dashboard(name="Lazy", slug="lazy-fail-ui", layout=[CARD]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        failed = {"n": 0}

        def once(route):
            if failed["n"] == 0:
                failed["n"] += 1
                route.abort()
            else:
                route.continue_()

        page.route("**/dashboards/js/component-builder.js", once)
        page.goto(f"{live_server.url}/smallstack/dashboards/d/lazy-fail-ui/")
        quiet = Quiet(page, busy=".dash-cell-loading")
        quiet.settle()
        try:
            page.click('[data-cell-menu="d1"]')
            page.click('#dash-card-menu [data-card-action="edit"]')
            page.wait_for_selector('#dash-card-dialog [role="alert"]')
            said = page.inner_text("#dash-card-dialog-body")
            assert "couldn't load" in said and "try again" in said, said
            assert page.query_selector("#dash-card-dialog #cb-form") is None  # no inert builder
            quiet.settle()
            page.click("#dash-card-dialog-x")
            page.click('[data-cell-menu="d1"]')
            page.click('#dash-card-menu [data-card-action="edit"]')
            page.wait_for_selector("#dash-card-dialog #cb-form")
            page.wait_for_function("() => (document.querySelector('#cb-tree') || {children: []}).children.length > 0")
            quiet.settle()
            assert failed["n"] == 1
            assert page.evaluate("() => typeof (window.SmallStackDashboards || {}).startComponentBuilder") == "function"
            assert errors == []
        finally:
            quiet.settle()
            context.close()
            browser.close()


def test_a_failed_editor_load_isnt_called_a_failed_save(live_server, monkeypatch):
    """G4-5: Edit layout fetches the editor's data; when that failed the box said
    "The layout wasn't saved:", though nothing was being saved."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_user("lazy-head-ui", password="x", is_staff=True))
    session = client.cookies["sessionid"].value
    Dashboard(name="Lazy", slug="lazy-head-ui", layout=[CARD]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        failed = {"n": 0}

        def once(route):
            if failed["n"] == 0:
                failed["n"] += 1
                route.abort()
            else:
                route.continue_()

        page.route("**/d/lazy-head-ui/editor/", once)
        page.goto(f"{live_server.url}/smallstack/dashboards/d/lazy-head-ui/")
        quiet = Quiet(page, busy=".dash-cell-loading")
        quiet.settle()
        try:
            page.click("#dash-edit")
            page.wait_for_selector("#dash-errors.open")
            heading = page.inner_text("#dash-errors strong")
            said = page.inner_text("#dash-errors")
            assert "saved" not in heading and "didn't open" in heading, heading
            assert "couldn't load" in said and "try again" in said, said
            quiet.settle()
            page.click("#dash-edit")  # the next try fetches again and arranges
            page.wait_for_selector("#dash-page.dash-editing")
            assert failed["n"] == 1
            assert not page.is_visible("#dash-errors.open")
            assert errors == []
        finally:
            quiet.settle()
            context.close()
            browser.close()
