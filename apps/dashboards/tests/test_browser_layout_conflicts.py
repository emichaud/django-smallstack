"""The page's real JavaScript against a dashboard an agent changed meanwhile (V3-1).

A browser test (marker ``ui``): opt-in with ``make ui-test``, which sets
``SMALLSTACK_UI_TESTS=1``; without it, or without Playwright, the module skips,
so ``make test`` stays fast and needs no browser. Drives the page in headless Chromium
against ``live_server``: the card menu's Remove keeps the agent's changes, and a
stale Save says so with a Reload button instead of undoing them."""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.boards import add_card, update_card
from apps.dashboards.models import Dashboard

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

User = get_user_model()


def _note(cid, x):
    return {"id": cid, "type": "text", "options": {"markdown": f"note {cid}"}, "x": x, "y": 0, "w": 3, "h": 2}


@pytest.fixture
def browser_page(live_server, monkeypatch):
    # Playwright's sync API runs an event loop in this thread; the ORM calls the
    # test makes between page actions are ordinary blocking ones.
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    user = User.objects.create_user("browser-staff", password="x", is_staff=True)
    client = Client()
    client.force_login(user)
    session = client.cookies["sessionid"].value
    Dashboard(name="Race", slug="race-ui", layout=[_note("c1", 0), _note("c2", 3), _note("c3", 6)]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        host = live_server.url.split("//", 1)[1].split(":")[0]
        context.add_cookies([{"name": "sessionid", "value": session, "domain": host, "path": "/"}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{live_server.url}/smallstack/dashboards/d/race-ui/")
        page.wait_for_selector("#dash-grid")
        yield page, errors
        browser.close()


def _cells():
    return {c["id"]: c for c in Dashboard.objects.get(slug="race-ui").layout}


def test_remove_from_the_card_menu_keeps_what_an_agent_changed(browser_page):
    page, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    assert update_card(board, "c2", {"title": "AGENT"})["ok"]
    assert add_card(board, {"type": "text", "id": "agentnote", "options": {"markdown": "a"}}, None)["ok"]
    with page.expect_navigation():
        page.click('[data-cell-menu="c3"]')
        page.click('#dash-card-menu [data-card-action="remove"]')
        page.click('#dash-card-menu [data-card-action="yes"]')
    cells = _cells()
    assert "c3" not in cells and cells["c2"]["title"] == "AGENT" and "agentnote" in cells
    assert errors == []


def test_a_stale_save_says_so_and_offers_a_reload(browser_page):
    page, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    assert update_card(board, "c2", {"title": "AGENT"})["ok"]
    page.click("#dash-edit")
    page.click("#dash-save")
    page.wait_for_selector("#dash-errors.open")
    text = page.inner_text("#dash-errors")
    assert "changed since you opened it" in text
    assert page.get_by_role("button", name="Reload the dashboard").is_visible()
    assert _cells()["c2"]["title"] == "AGENT"
    assert errors == []
