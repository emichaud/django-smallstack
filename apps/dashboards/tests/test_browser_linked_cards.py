"""The Edit card dialog's Linked cards, in a real browser (main review T4-2, T2-1).

A browser test (marker ``ui``): opt-in with ``make ui-test``; without
``SMALLSTACK_UI_TESTS`` or Playwright the module skips. A design that can't
send its clicks (single stat, gauge, table) has no *Send clicks to* field, so
the builder must not keep a ``publish`` for it either: switching a sending pie
to a single stat used to keep the hidden channel and Save was refused (422)
over a field the dialog didn't show. Same rule as test_browser_layout_conflicts:
the test thread touches the database only while the page is quiet."""

from __future__ import annotations

import json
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
SRC = {"dataset": "smallstack_requests", "filter_tree": {}, "agg": "count", "measure": "", "period_field": "timestamp"}
PIE = {"id": "p", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "By method",
       "options": {"dimension": "method", "publish": "verb"}}
STAT = {"id": "s", "type": "metric", **SRC, "x": 4, "y": 0, "w": 3, "h": 2, "title": "Legacy",
        "options": {"publish": "old"}}
TABLE = {"id": "t", "type": "table", **SRC, "x": 0, "y": 3, "w": 6, "h": 4, "title": "Legacy table",
         "options": {"publish": "lgy", "listen": {"channel": "verb"}}}


@pytest.fixture
def browser_page(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    user = User.objects.create_user("lk-browser", password="x", is_staff=True)
    client = Client()
    client.force_login(user)
    session = client.cookies["sessionid"].value
    d = Dashboard(name="Links", slug="links-ui", layout=[PIE])
    d.save()
    # A single stat stored with a publish before the rule (as v0.35.1 saved it).
    Dashboard.objects.filter(pk=d.pk).update(layout=[PIE, STAT, TABLE])
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 1000})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{live_server.url}/smallstack/dashboards/d/links-ui/")
        quiet = Quiet(page, busy=".dash-cell-loading")
        quiet.settle()
        try:
            yield page, quiet, errors
        finally:
            quiet.settle()
            context.close()
            browser.close()


def _cells():
    return {c["id"]: c for c in Dashboard.objects.get(slug="links-ui").layout}


def _open_edit_card(page, quiet, cell_id):
    page.click(f'[data-cell-menu="{cell_id}"]')
    page.click('#dash-card-menu [data-card-action="edit"]')
    page.wait_for_selector("#dash-card-dialog #cb-form")
    quiet.settle()


def _options(page):
    return json.loads(page.eval_on_selector('#cb-form [name="options"]', "e => e.value") or "{}")


def _pick(page, quiet, kind):
    page.click(f'#cb-form .cb-tile[data-type="{kind}"]')
    quiet.settle()


def test_a_sending_pie_switched_to_a_single_stat_saves_without_its_channel(browser_page):
    page, quiet, errors = browser_page
    _open_edit_card(page, quiet, "p")
    assert _options(page)["publish"] == "verb"
    _pick(page, quiet, "metric")
    assert "publish" not in _options(page)  # set aside with the field it belongs to
    assert page.query_selector("#cb-link-publish") is None
    _pick(page, quiet, "pie")
    assert page.input_value("#cb-link-publish") == "verb"  # and back with the design that sends
    _pick(page, quiet, "metric")
    with page.expect_navigation():
        page.click("#cb-form .cb-dialog-actions button[type=submit]")
    quiet.settle()
    saved = _cells()["p"]
    assert saved["type"] == "metric" and "publish" not in saved.get("options", {})
    assert errors == []


def _listen_to(page, choice, typed=""):
    """Narrowed by clicks on: pick a sending card (``ch:<channel>``), or "Other channel
    name…" and type one. The typed box shows only for "Other" (since the picker, 31a25ffd)."""
    page.eval_on_selector("#cb-link-pick", "e => { e.closest('details').open = true; }")  # Linked cards, folded
    page.select_option("#cb-link-pick", choice)
    if typed:
        assert page.is_visible("#cb-link-listen")
        page.fill("#cb-link-listen", typed)
        page.dispatch_event("#cb-link-listen", "change")
    else:
        assert page.is_hidden("#cb-link-listen")


def _save(page, quiet):
    with page.expect_navigation():
        page.click("#cb-form .cb-dialog-actions button[type=submit]")
    quiet.settle()


@pytest.mark.parametrize(
    "choice, typed",
    [
        ("ch:verb", ""),  # the pie that sends, picked by name
        ("other", "verb"),  # the same channel, typed under "Other channel name…"
    ],
)
def test_a_legacy_stat_with_a_channel_can_be_edited_in_the_dialog(browser_page, choice, typed):
    """A single stat stored with a publish (before the rule) opens without it and saves a
    listen either way the dialog offers. The test filled the typed box straight, which the
    picker now shows only for "Other channel name…" (main-review C1-13, T4-7)."""
    page, quiet, errors = browser_page
    _open_edit_card(page, quiet, "s")
    assert "publish" not in _options(page)
    page.fill('#cb-form [name="name"]', "Edited")
    _listen_to(page, choice, typed)
    assert _options(page)["listen"] == {"channel": "verb"}
    # "…to this card's column" offers what a slice can land on: the filters (T2-5).
    offered = set(page.eval_on_selector_all("#cb-link-to option", "os => os.map(o => o.value)")) - {""}
    from apps.datasets.core import get_dataset

    assert offered and offered <= set(get_dataset("smallstack_requests").filter_column_types())
    _save(page, quiet)
    saved = _cells()["s"]
    assert saved["title"] == "Edited" and saved["options"] == {"listen": {"channel": "verb"}}
    assert errors == []


def test_a_retitle_of_a_legacy_table_in_the_dialog_keeps_it_as_stored(browser_page):
    """G11-1: the builder fills a table's defaults (rows, totals), so the save
    read as a design change and dropped the stored publish."""
    page, quiet, errors = browser_page
    _open_edit_card(page, quiet, "t")
    page.fill('#cb-form [name="name"]', "Legacy table (edited)")
    with page.expect_navigation():
        page.click("#cb-form .cb-dialog-actions button[type=submit]")
    quiet.settle()
    saved = _cells()["t"]
    assert saved["title"] == "Legacy table (edited)" and saved["options"] == TABLE["options"]
    assert errors == []
