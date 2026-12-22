"""What went wrong on a dashboard says what it was, in a real browser (G5-5, G5-6).

Opt-in (``make ui-test``). The box above the cards headed every message "The
layout wasn't saved:" unless its caller named another heading, so a card added
with its sender not switched on read "The layout wasn't saved: The card was
added, but: …", and a removal or a copy that failed sat under the same heading
(each is read back here with its request refused).
And when the editor's stylesheet failed, Edit layout said "The card editor
couldn't load", naming an editor the person hadn't opened."""

from __future__ import annotations

import json
import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import SOURCE_MANUAL, Dashboard, Metric
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

SLUG = "headings-ui"
SRC = {"dataset": "smallstack_requests", "filter_tree": {}, "agg": "count", "measure": "", "period_field": "timestamp"}
# A pie that could send its clicks but doesn't yet: Add card's "Narrowed by clicks on" offers to switch it on.
PIE = {"id": "p", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "By method",
       "options": {"dimension": "method"}}
NOTE = {"id": "n", "type": "text", "options": {"markdown": "a note"}, "x": 4, "y": 0, "w": 4, "h": 2}
# A card over a dataset metric: its menu offers "Give it its own metric" (a copy).
SHARED = {"id": "m", "type": "metric", "metric": "headings_req", "x": 8, "y": 0, "w": 3, "h": 2}


@pytest.fixture
def opened(live_server, monkeypatch):
    """``open_(route=None)`` → the page, its Quiet and its errors; ``route`` is
    ``(pattern, handler)`` set up before the page loads."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    user = get_user_model().objects.create_user("headings-ui", password="x", is_staff=True)
    client.force_login(user)
    Metric.objects.create(name="Sales", key="headings_ui", source=SOURCE_MANUAL, created_by=user)
    Metric(key="headings_req", name="Requests", dataset="smallstack_requests").save()
    session = client.cookies["sessionid"].value
    Dashboard(name="Headings", slug=SLUG, layout=[PIE, NOTE, SHARED]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        quiet = Quiet(page, busy=".dash-cell-loading")

        def open_(route=None):
            if route:
                page.route(*route)
            page.goto(f"{live_server.url}/smallstack/dashboards/d/{SLUG}/")
            quiet.settle()
            return page, quiet, errors

        try:
            yield open_
        finally:
            quiet.stop()
            context.close()
            browser.close()


def _said(page):
    page.wait_for_selector("#dash-errors.open")
    return page.inner_text("#dash-errors strong"), page.inner_text("#dash-errors ul")


def test_a_failed_editor_stylesheet_names_what_failed_not_the_card_editor(opened):
    failed = {"n": 0}

    def once(route):
        if failed["n"] == 0:
            failed["n"] += 1
            route.abort()
        else:
            route.continue_()

    page, quiet, errors = opened(("**/dashboards/css/dashboards-editor*.css", once))
    page.click("#dash-edit")
    heading, said = _said(page)
    assert heading == "Edit layout didn't open:"
    assert "card editor" not in said and "styles and scripts couldn't load" in said, said
    assert failed["n"] == 1
    quiet.settle()
    page.click("#dash-edit")  # the next try loads it and arranges
    page.wait_for_selector("#dash-page.dash-editing")
    assert errors == []


def test_a_card_added_without_its_sender_switched_on_isnt_a_failed_save(opened):
    def refuse_patch(route):
        if route.request.method == "PATCH":
            route.fulfill(status=422, content_type="application/json", body=json.dumps({"problems": ["Not today."]}))
        else:
            route.continue_()

    page, quiet, errors = opened(("**/api/boards/*/cells/p/", refuse_patch))
    page.click("#dash-edit")
    page.wait_for_selector("#dash-page.dash-editing")
    quiet.settle()
    page.click("#dash-add")
    page.select_option("#dash-add-type", "metric")
    page.select_option("#dash-add-metric", "headings_ui")
    page.click(".dash-link-fields summary")  # folded: "Linked cards (optional)"
    page.select_option("#dash-add-listen-pick", "wire:p")
    page.click('#dash-add-form button[type="submit"]')
    heading, said = _said(page)
    assert heading == "The card was added, but:", heading
    assert said == "Not today.", said
    quiet.settle()
    assert len(Dashboard.objects.get(slug=SLUG).layout) == 4  # it was
    assert errors == []


def test_a_failed_removal_says_the_card_wasnt_removed(opened):
    def refuse(route):
        route.fulfill(status=409, content_type="application/json", body=json.dumps({"errors": ["Not now."]}))

    page, quiet, errors = opened(("**/cells/n/remove/", refuse))
    page.click('[data-cell-menu="n"]')
    page.click('#dash-card-menu [data-card-action="remove"]')
    page.click('#dash-card-menu [data-card-action="yes"]')
    heading, said = _said(page)
    assert heading == "The card wasn't removed:", heading
    assert said == "Not now."
    assert errors == []


def test_a_failed_copy_says_the_card_wasnt_copied(opened):
    def refuse(route):
        route.fulfill(status=422, content_type="application/json", body=json.dumps({"errors": ["Not that one."]}))

    page, quiet, errors = opened(("**/cards/m/copy/", refuse))
    page.click('[data-cell-menu="m"]')
    page.click('#dash-card-menu [data-card-action="own-metric"]')
    page.click('#dash-card-menu [data-card-action="yes"]')
    heading, said = _said(page)
    assert heading == "The card wasn't copied:", heading
    assert said == "Not that one."
    assert errors == []


def test_an_add_lost_on_the_network_says_the_card_wasnt_added(opened):
    """G6-2: the add's own catch still fell back to "The layout wasn't saved:"."""

    def drop_post(route):
        if route.request.method == "POST":
            route.abort()
        else:
            route.continue_()

    page, quiet, errors = opened(("**/api/boards/*/cells/", drop_post))
    page.click("#dash-edit")
    page.wait_for_selector("#dash-page.dash-editing")
    quiet.settle()
    page.click("#dash-add")
    page.select_option("#dash-add-type", "text")
    page.fill('#dash-add-form textarea[name="markdown"]', "lost")
    page.click('#dash-add-form button[type="submit"]')
    heading, said = _said(page)
    assert heading == "The card wasn't added:", heading
    assert said == "Network error — try again."
    quiet.settle()
    assert len(Dashboard.objects.get(slug=SLUG).layout) == 3  # nothing added
    assert errors == []
