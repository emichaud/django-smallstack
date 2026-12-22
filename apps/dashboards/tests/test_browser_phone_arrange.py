"""Arranging on a phone keeps the desktop layout, in a real browser (G4-9).

Opt-in (``make ui-test``). Below the grid's breakpoint (700 px, ``columnOpts``)
gridstack shows the cards as one column, and its nodes then hold the list's
places: x 0, w 1, restacked. Save layout and Add card read those nodes, so an
untouched save on a phone stored every card 1/12 wide on the desktop. Now a
one-column grid arranges by adding and removing only (the cards stay put, a
note says why) and a save sends the 12-column places. Each case reads the
stored layout back."""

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

SLUG = "phone-arrange-ui"
DESKTOP = {"d1": (0, 0, 3, 2), "t1": (3, 0, 3, 2), "w1": (6, 0, 6, 3), "b1": (0, 2, 4, 2)}


def _note(cid):
    x, y, w, h = DESKTOP[cid]
    return {"id": cid, "type": "text", "options": {"markdown": f"note {cid}"}, "x": x, "y": y, "w": w, "h": h}


def _stored():
    return {c["id"]: (c["x"], c["y"], c["w"], c["h"]) for c in Dashboard.objects.get(slug=SLUG).layout}


@pytest.fixture
def opened(live_server, monkeypatch):
    """``open_(width)`` → a page on the dashboard, signed in as someone who can edit it."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_user("phone-arrange", password="x", is_staff=True))
    session = client.cookies["sessionid"].value
    Dashboard(name="Phone", slug=SLUG, layout=[_note(c) for c in DESKTOP]).save()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        held = []

        def open_(width):
            mobile = width < 700
            context = browser.new_context(
                viewport={"width": width, "height": 800}, is_mobile=mobile, has_touch=mobile
            )
            context.add_init_script(COUNT_REQUESTS)
            context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(f"{live_server.url}/smallstack/dashboards/d/{SLUG}/")
            quiet = Quiet(page, busy=".dash-cell-loading")
            quiet.settle()
            held.append((context, quiet))
            return page, quiet, errors

        try:
            yield open_
        finally:
            for context, quiet in held:
                quiet.stop()
                context.close()
            browser.close()


def _arrange(page, quiet):
    page.click("#dash-edit")
    page.wait_for_selector("#dash-page.dash-editing")
    quiet.settle()


def test_an_untouched_save_on_a_phone_keeps_the_desktop_layout(opened):
    page, quiet, errors = opened(360)
    _arrange(page, quiet)
    with page.expect_navigation():
        page.click("#dash-save")
    quiet.settle()
    assert _stored() == DESKTOP
    assert errors == []


def test_a_phone_says_how_arranging_works_there_and_the_cards_stay_put(opened):
    page, quiet, errors = opened(360)
    _arrange(page, quiet)
    assert page.is_visible("#dash-edit-narrow")
    assert page.evaluate("() => document.getElementById('dash-grid').classList.contains('grid-stack-static')")
    assert errors == []


def test_add_card_on_a_phone_keeps_the_others_where_they_were(opened):
    page, quiet, errors = opened(360)
    _arrange(page, quiet)
    page.click("#dash-add")
    page.select_option("#dash-add-type", "text")
    page.fill('#dash-add-form textarea[name="markdown"]', "added on a phone")
    with page.expect_navigation():
        page.click('#dash-add-form button[type="submit"]')
    quiet.settle()
    stored = _stored()
    added = [cid for cid in stored if cid not in DESKTOP]
    assert len(added) == 1 and stored[added[0]][2] > 1, stored  # the new card isn't 1/12 wide either
    assert {cid: stored[cid] for cid in DESKTOP} == DESKTOP
    # Back in arranging at the new card, still in one column: Save layout keeps it all.
    page.wait_for_selector("#dash-page.dash-editing")
    quiet.settle()
    with page.expect_navigation():
        page.click("#dash-save")
    quiet.settle()
    assert {cid: _stored()[cid] for cid in DESKTOP} == DESKTOP
    assert errors == []


def test_remove_on_a_phone_takes_only_that_card(opened):
    page, quiet, errors = opened(360)
    _arrange(page, quiet)
    page.click('[data-remove="t1"]')
    with page.expect_navigation():
        page.click("#dash-save")
    quiet.settle()
    assert _stored() == {cid: place for cid, place in DESKTOP.items() if cid != "t1"}
    assert errors == []


def test_a_desktop_arranged_then_narrowed_saves_the_desktop_places(opened):
    """Arranging opened wide, the window then narrowed to one column before Save."""
    page, quiet, errors = opened(1280)
    _arrange(page, quiet)
    page.set_viewport_size({"width": 360, "height": 800})
    page.wait_for_function("() => !document.querySelector('#dash-grid.gs-12')")  # gridstack went to one column
    with page.expect_navigation():
        page.click("#dash-save")
    quiet.settle()
    assert _stored() == DESKTOP
    assert errors == []


def test_a_move_made_wide_survives_narrowing_before_save(opened):
    """A card moved on the 12-column grid, then the window narrowed: the save
    sends that move, and the rest as they were."""
    page, quiet, errors = opened(1280)
    _arrange(page, quiet)
    page.evaluate(
        "() => { const el = document.getElementById('dash-grid');"
        " el.gridstack.update(el.querySelector('[gs-id=\"b1\"]'), {x: 4, w: 2}); }"
    )
    page.set_viewport_size({"width": 360, "height": 800})
    page.wait_for_function("() => !document.querySelector('#dash-grid.gs-12')")
    with page.expect_navigation():
        page.click("#dash-save")
    quiet.settle()
    stored = _stored()
    assert stored["b1"] == (4, 2, 2, 2), stored
    assert {cid: stored[cid] for cid in ("d1", "t1", "w1")} == {cid: DESKTOP[cid] for cid in ("d1", "t1", "w1")}
    assert errors == []


def test_remove_in_one_column_then_widen_keeps_the_others_places(opened):
    """A card removed in one column, then the window widened past the breakpoint
    (a tablet rotated) before Save (G5-2): gridstack rebuilt the 12-column grid
    from the list's order without the card, and the save stored that. The
    others keep their stored places, on the page and in the save."""
    page, quiet, errors = opened(360)
    _arrange(page, quiet)
    page.click('[data-remove="t1"]')
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_function("() => document.querySelector('#dash-grid.gs-12')")
    page.wait_for_function("() => document.getElementById('dash-edit-narrow').hidden")  # fitEditing ran
    shown = page.evaluate(
        "() => Object.fromEntries(document.getElementById('dash-grid').gridstack.engine.nodes"
        ".map(n => [n.id, [n.x, n.y, n.w, n.h]]))"
    )
    kept = {cid: place for cid, place in DESKTOP.items() if cid != "t1"}
    assert {cid: tuple(p) for cid, p in shown.items()} == kept
    with page.expect_navigation():
        page.click("#dash-save")
    quiet.settle()
    assert _stored() == kept
    assert errors == []


@pytest.mark.parametrize("width, narrow", [(360, True), (1280, False)])
def test_the_edit_band_says_only_what_applies_at_that_width(opened, width, narrow):
    """In one column the band doesn't also say "Drag a card to move it" above
    the note that says moving isn't possible there (G5-3); wide, no note."""
    page, quiet, errors = opened(width)
    _arrange(page, quiet)
    assert page.is_visible("#dash-edit-narrow") is narrow
    band = page.inner_text(".dash-edit-band")
    assert ("Drag a card" in band) is not narrow, band
    assert errors == []
