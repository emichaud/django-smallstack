"""The first paint matches gridstack's, in a real browser (main review T1-1).

Opt-in (``make ui-test``). A stored layout with an empty row (a card removed)
is loaded twice at 1280 px: once with gridstack's script blocked (the CSS grid
alone, what paints first) and once with it running. Every card must sit at the
same place in both, or the page shifts when gridstack starts."""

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


def _note(cid, x, y, w, h):
    return {"id": cid, "type": "text", "options": {"markdown": cid}, "x": x, "y": y, "w": w, "h": h}


def test_a_layout_with_an_empty_row_paints_where_gridstack_puts_it(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    user = get_user_model().objects.create_user("fp-browser", password="x", is_staff=True)
    client = Client()
    client.force_login(user)
    session = client.cookies["sessionid"].value
    d = Dashboard(name="Gap", slug="gap-ui", layout=[_note("a", 0, 0, 12, 2)])
    d.save()
    Dashboard.objects.filter(pk=d.pk).update(
        layout=[_note("a", 0, 0, 12, 2), _note("c", 0, 6, 6, 3), _note("d", 6, 6, 6, 3)]
    )
    boxes = {}
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        for gridstack in (False, True):
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.add_init_script(COUNT_REQUESTS)
            context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
            page = context.new_page()
            if not gridstack:
                page.route("**/gridstack-all*.js", lambda route: route.abort())
            page.goto(f"{live_server.url}/smallstack/dashboards/d/gap-ui/")
            quiet = Quiet(page, busy=".dash-cell-loading")
            quiet.settle()
            if gridstack:
                page.wait_for_function("() => !!document.querySelector('.grid-stack.grid-stack-static, .gs-12')")
            boxes[gridstack] = page.evaluate(
                """() => Object.fromEntries([...document.querySelectorAll('.grid-stack-item')].map(e => {
                    const r = e.getBoundingClientRect();
                    return [e.getAttribute('gs-id'), [Math.round(r.top + scrollY), Math.round(r.left)]];
                }))"""
            )
            quiet.settle()
            context.close()
        browser.close()
    assert boxes[False].keys() == {"a", "c", "d"}
    for cid, (top, left) in boxes[True].items():
        css_top, css_left = boxes[False][cid]
        assert abs(top - css_top) <= 2 and abs(left - css_left) <= 2, (cid, boxes)
