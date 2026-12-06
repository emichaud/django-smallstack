"""The page's real JavaScript against a dashboard an agent changed meanwhile (V3-1).

A browser test (marker ``ui``): opt-in with ``make ui-test``, which sets
``SMALLSTACK_UI_TESTS=1``; without it, or without Playwright, the module skips,
so ``make test`` stays fast and needs no browser. Drives the page in headless Chromium
against ``live_server``: the card menu's Remove keeps the agent's changes, and a
stale Save says so with a Reload button instead of undoing them.

**One rule keeps it deterministic: the test thread touches the database only
while the page is quiet** (``Quiet.settle``, ``apps/smallstack/tests/browser_support.py``).
Under ``live_server`` the test
database is SQLite in memory, and Django hands the server's request threads the
test thread's own connection. A request still running when the test writes (an
``UPDATE`` beside the ``SELECT`` a lazy card's load is iterating) is "database
table is locked"; one still running when the test ends races the flush, and the
next test's page met a half-flushed session and was sent to the login page.
That is what made these tests fail now and then, in setup or teardown, more
often under ``-n 4``. Settling waits for the condition itself (every request
the page made has its whole response, the page is loaded, no card still says
"Loading…"), never for a fixed time."""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.boards import add_card, update_card
from apps.dashboards.models import Dashboard
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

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
        context.add_init_script(COUNT_REQUESTS)
        # The cookie for the exact origin the page is served from.
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{live_server.url}/smallstack/dashboards/d/race-ui/")
        quiet = Quiet(page, busy=".dash-cell-loading")
        quiet.settle()  # the lazy cards and the theme sync are in before the test writes
        try:
            yield page, quiet, errors
        finally:
            # Nothing may still be running on the server when the database is
            # flushed after this test, or the next test meets the remains.
            quiet.settle()
            context.close()
            browser.close()


def _cells():
    return {c["id"]: c for c in Dashboard.objects.get(slug="race-ui").layout}


def test_remove_from_the_card_menu_keeps_what_an_agent_changed(browser_page):
    page, quiet, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    assert update_card(board, "c2", {"title": "AGENT"})["ok"]
    assert add_card(board, {"type": "text", "id": "agentnote", "options": {"markdown": "a"}}, None)["ok"]
    with page.expect_navigation():
        page.click('[data-cell-menu="c3"]')
        page.click('#dash-card-menu [data-card-action="remove"]')
        page.click('#dash-card-menu [data-card-action="yes"]')
    quiet.settle()  # the reloaded page's cards are in
    cells = _cells()
    assert "c3" not in cells and cells["c2"]["title"] == "AGENT" and "agentnote" in cells
    assert errors == []


def test_a_stale_save_says_so_and_offers_a_reload(browser_page):
    page, quiet, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    assert update_card(board, "c2", {"title": "AGENT"})["ok"]
    page.click("#dash-edit")
    page.click("#dash-save")
    page.wait_for_selector("#dash-errors.open")
    text = page.inner_text("#dash-errors")
    assert "changed since you opened it" in text
    assert page.get_by_role("button", name="Reload the dashboard").is_visible()
    quiet.settle()
    assert _cells()["c2"]["title"] == "AGENT"
    assert errors == []


def test_add_card_after_an_agents_change_adds_it_and_keeps_theirs(browser_page):
    # W3-9: the page's Add card used the whole-layout save with the version the
    # page loaded: a 409, and the card the person built was gone.
    page, quiet, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    assert update_card(board, "c2", {"title": "AGENT"})["ok"]
    page.click("#dash-edit")
    page.click("#dash-add")
    page.select_option("#dash-add-type", "text")
    page.fill('#dash-add-form textarea[name="markdown"]', "the person's note")
    with page.expect_navigation():
        page.click('#dash-add-form button[type="submit"]')
    quiet.settle()
    cells = _cells()
    assert cells["c2"]["title"] == "AGENT"
    assert any((c.get("options") or {}).get("markdown") == "the person's note" for c in cells.values())
    assert errors == []


def _open_edit_card(page, quiet, cell_id):
    page.click(f'[data-cell-menu="{cell_id}"]')
    page.click('#dash-card-menu [data-card-action="edit"]')
    page.wait_for_selector("#dash-card-dialog #cb-form")
    quiet.settle()  # the builder's own previews are in


def test_edit_card_conflict_keeps_what_was_typed_and_save_again_works(browser_page, live_server):
    # X2-8 (and X2-1, X2-4): a dataset card with a filter; an agent changes it while
    # the dialog is open; Save is refused, what the person typed stays, Save again saves it.
    page, quiet, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    mine = {"field": "status_code", "op": ">=", "value": 400}
    source = {"dataset": "smallstack_requests", "agg": "count", "period_field": "timestamp"}
    assert add_card(board, {"type": "metric", "id": "d1", "x": 0, "y": 2, **source, "filter_tree": mine}, None)["ok"]
    page.goto(f"{live_server.url}/smallstack/dashboards/d/race-ui/")
    quiet.settle()
    _open_edit_card(page, quiet, "d1")
    assert update_card(board, "d1", {"filter_tree": {"field": "status_code", "op": ">=", "value": 500}})["ok"]
    page.fill('#cb-form [name="name"]', "Mine")
    page.click("#cb-form .cb-dialog-actions button[type=submit]")
    page.wait_for_selector("#cb-form .crud-form-errors")
    quiet.settle()
    assert "changed while you edited it" in page.inner_text("#cb-form .crud-form-errors")
    kept = page.evaluate("""() => {
        const f = document.querySelector("#cb-form");
        return {
            name: f.querySelector('[name="name"]').value,
            dataset: f.querySelector('[name="dataset"]').value,
            tree: f.querySelector('[name="filter_tree"]').value,
            focusInDialog: !!document.activeElement.closest("#dash-card-dialog"),
        };
    }""")
    assert kept["name"] == "Mine" and kept["dataset"] == "smallstack_requests", kept
    assert '"value": 400' in kept["tree"].replace("'", '"') or ": 400" in kept["tree"], kept
    assert kept["focusInDialog"], kept
    with page.expect_navigation():
        page.click("#cb-form .cb-dialog-actions button[type=submit]")
    quiet.settle()
    saved = _cells()["d1"]
    assert saved["title"] == "Mine" and saved["filter_tree"]["value"] == 400
    assert errors == []


def test_a_card_removed_while_its_dialog_is_open_says_so(browser_page):
    # X2-3: it said "Check your connection".
    page, quiet, errors = browser_page
    _open_edit_card(page, quiet, "c2")
    board = Dashboard.objects.get(slug="race-ui")
    from apps.dashboards.boards import remove_card

    assert remove_card(board, "c2")["ok"]
    page.fill('#cb-form [name="name"]', "Mine")
    page.click("#cb-form .cb-dialog-actions button[type=submit]")
    page.wait_for_selector(".cb-dialog-failed")
    quiet.settle()
    assert "removed from the dashboard" in page.inner_text(".cb-dialog-failed")
    assert errors == []


def test_the_settings_page_saves_a_rename_beside_a_multi_line_description(browser_page, live_server):
    # Q2-2: the browser posts a textarea with CRLF, the stored text is LF: an
    # untouched multi-line description looked changed, and an agent's change to
    # it made the page refuse a rename it had nothing to do with.
    page, quiet, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    Dashboard.objects.filter(pk=board.pk).update(description="line one\nline two")
    page.goto(f"{live_server.url}/smallstack/dashboards/boards/{board.pk}/edit/")
    quiet.settle()
    agents = "line one\nline two\nline three"
    Dashboard.objects.filter(pk=board.pk).update(description=agents)  # an agent's change while the page is open
    page.fill('#df-form [name="name"]', "Renamed in the browser")
    with page.expect_navigation():
        page.click('#df-form button[type="submit"]')
    quiet.settle()
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.name == "Renamed in the browser", page.inner_text("body")[:400]
    assert stored.description == agents  # the agent's change stays, untouched by the page
    # Q3-1: a rename with nobody else writing leaves the stored text byte for byte (no CRLF).
    page.goto(f"{live_server.url}/smallstack/dashboards/boards/{board.pk}/edit/")
    quiet.settle()
    page.fill('#df-form [name="name"]', "Renamed again")
    with page.expect_navigation():
        page.click('#df-form button[type="submit"]')
    quiet.settle()
    again = Dashboard.objects.get(pk=board.pk)
    assert again.name == "Renamed again" and again.description == agents and "\r" not in again.description
    assert errors == []


def _add_text_card(page, text):
    page.click("#dash-add")
    page.select_option("#dash-add-type", "text")
    page.fill('#dash-add-form textarea[name="markdown"]', text)
    page.click('#dash-add-form button[type="submit"]')


def _resize(page, cell_id, w):
    """Resize a card the way dragging its corner does: through the page's GridStack."""
    page.evaluate(
        """([id, w]) => {
            const grid = document.querySelector('.grid-stack').gridstack;
            grid.update(document.querySelector('.grid-stack-item[gs-id="' + id + '"]'), { w: w });
        }""",
        [cell_id, w],
    )


def test_adding_a_card_after_a_resize_saves_both_and_comes_back_arranging_at_it(browser_page):
    # The user's 7e26dec (back in edit mode at the new card) with W3-9's safety
    # (the moves saved with the version, the card added on its own).
    page, quiet, errors = browser_page
    page.click("#dash-edit")
    _resize(page, "c1", 2)
    with page.expect_navigation():
        _add_text_card(page, "added while arranging")
    quiet.settle()
    page.wait_for_selector(".dash-just-added")
    state = page.evaluate("""() => ({
        editing: document.getElementById('dash-page').classList.contains('dash-editing'),
        url: location.search,
        added: document.querySelector('.dash-just-added').getAttribute('gs-id'),
    })""")
    assert state["editing"] and "arrange" not in state["url"], state
    cells = _cells()
    assert cells["c1"]["w"] == 2  # the unsaved resize was saved
    new = next(c for c in cells.values() if (c.get("options") or {}).get("markdown") == "added while arranging")
    assert state["added"] == new["id"]
    assert errors == []


def test_adding_a_card_after_a_resize_when_an_agent_changed_the_board_keeps_the_card(browser_page):
    page, quiet, errors = browser_page
    board = Dashboard.objects.get(slug="race-ui")
    page.click("#dash-edit")
    _resize(page, "c1", 2)
    assert update_card(board, "c2", {"title": "AGENT"})["ok"]
    _add_text_card(page, "added despite the conflict")
    page.wait_for_selector("#dash-errors.open")
    quiet.settle()
    text = page.inner_text("#dash-errors")
    assert "changed since you opened it" in text and "Your new card was added" in text
    assert page.get_by_role("button", name="Reload the dashboard").is_visible()
    cells = _cells()
    assert cells["c2"]["title"] == "AGENT"  # the agent's change stays
    assert cells["c1"]["w"] == 3  # the stale resize wasn't saved
    assert any((c.get("options") or {}).get("markdown") == "added despite the conflict" for c in cells.values())
    assert errors == []
