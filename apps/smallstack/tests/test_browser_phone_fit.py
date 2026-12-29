"""The API and MCP admin pages fit a 360px phone, in a real browser (page experience).

Opt-in (``make ui-test``). Their section tabs were a bespoke flex row: four tabs
with counts made /smallstack/api/ 413px wide at 360, and the whole page,
topbar and cookie banner included, scrolled sideways (the page-experience
battery's ``mobile.fits-360``). In a ``.tab-bar`` the tabs scroll on their own
(test_tab_bars.py holds the markup)."""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("path", ["/smallstack/api/", "/smallstack/mcp/"])
def test_the_admin_page_fits_a_phone(live_server, monkeypatch, path):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_superuser("fit-ui", password="x"))
    session = client.cookies["sessionid"].value
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True, device_scale_factor=2
        )
        context.add_init_script(COUNT_REQUESTS)
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        page.goto(f"{live_server.url}{path}")
        quiet = Quiet(page)
        quiet.settle()
        try:
            width = page.evaluate("() => Math.max(document.scrollingElement.scrollWidth, window.innerWidth)")
            tabs = page.evaluate("() => document.querySelectorAll('.tab-bar .tab-btn').length")
            assert width <= 360, f"{path} is {width}px wide at 360"
            assert tabs >= 3  # the tabs are there, in their own scroll box
        finally:
            quiet.settle()
            context.close()
            browser.close()


def _staff_page(live_server, monkeypatch, *, width: int, mobile: bool):
    """A superuser's page at ``width`` (yields the page; closes it all after)."""
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    user = get_user_model().objects.create_superuser("fit-ui-tabs", password="x")
    client.force_login(user)
    session = client.cookies["sessionid"].value
    pw = sync_api.sync_playwright().start()
    browser = pw.chromium.launch()
    context = browser.new_context(
        viewport={"width": width, "height": 740},
        is_mobile=mobile,
        has_touch=mobile,
        device_scale_factor=2 if mobile else 1,
    )
    context.add_init_script(COUNT_REQUESTS)
    context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    return pw, browser, context, user


#: Every API and MCP admin page (G2-4: endpoints 754px, activity 584–950px,
#: limits 489px and a tool's page 542px wide at 360, from their tables, the
#: activity filter row and the tool page's two-column grid).
ADMIN_PAGES = [
    "/smallstack/api/",
    "/smallstack/api/endpoints/",
    "/smallstack/api/activity/",
    "/smallstack/api/limits/",
    "/smallstack/mcp/",
    "/smallstack/mcp/tools/",
    "/smallstack/mcp/activity/",
    "/smallstack/mcp/tools/access_check_permission/",
]


def test_every_api_and_mcp_admin_page_fits_a_phone(live_server, monkeypatch):
    from apps.activity.models import RequestLog
    from apps.smallstack.models import APIToken

    pw, browser, context, user = _staff_page(live_server, monkeypatch, width=360, mobile=True)
    # Data that makes the tables wide: long request paths, a token of its own limit.
    token, _ = APIToken.create_token(user, name="a token with a rather long name for its column")
    token.rate_limit = 30
    token.save(update_fields=["rate_limit"])
    for i in range(3):
        RequestLog.objects.create(
            path=f"/api/datasets/smallstack_log_records/rows/?logger=apps.access&period=last_30_days&n={i}",
            method="GET",
            status_code=404,
            user=user,
            api_token=token,
            ip_address="198.51.100.77",
            user_agent="sqlmap/1.7 (https://sqlmap.org)",
            response_time_ms=12,
        )
    page = context.new_page()
    quiet = Quiet(page)
    try:
        wide = {}
        for path in ADMIN_PAGES:
            page.goto(f"{live_server.url}{path}")
            quiet.settle()
            width = page.evaluate("() => Math.max(document.scrollingElement.scrollWidth, window.innerWidth)")
            if width > 360:
                wide[path] = width
        assert not wide, f"wider than a 360px phone: {wide}"
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


def test_a_tab_bar_doesnt_clip_the_keyboard_focus_ring(live_server, monkeypatch):
    """G2-1: the bar scrolls (overflow-x), which clips anything drawn past its
    box; the ring sat 2px outside the tab, so only one edge of it showed."""
    pw, browser, context, _ = _staff_page(live_server, monkeypatch, width=1280, mobile=False)
    page = context.new_page()
    quiet = Quiet(page)
    try:
        page.goto(f"{live_server.url}/smallstack/api/endpoints/")
        quiet.settle()
        for _ in range(60):
            page.keyboard.press("Tab")
            if page.evaluate("() => !!document.activeElement.closest('.tab-bar')"):
                break
        ring = page.evaluate(
            """() => {
                const tab = document.activeElement, bar = tab.closest('.tab-bar');
                const s = getComputedStyle(tab), r = tab.getBoundingClientRect(), b = bar.getBoundingClientRect();
                const out = parseFloat(s.outlineOffset) + parseFloat(s.outlineWidth);
                return {style: s.outlineStyle, width: parseFloat(s.outlineWidth),
                        inside: r.top - out >= b.top - 0.5 && r.bottom + out <= b.bottom + 0.5
                             && r.left - out >= b.left - 0.5 && r.right + out <= b.right + 0.5};
            }"""
        )
        assert ring["style"] != "none" and ring["width"] >= 2, ring
        assert ring["inside"], f"the focus ring reaches past the tab bar's scroll box: {ring}"
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


def test_the_active_tab_is_in_view_and_the_bar_shows_it_scrolls(live_server, monkeypatch):
    """G2-2: at 360 the Limits tab sat past the bar's right edge, with no cue."""
    pw, browser, context, _ = _staff_page(live_server, monkeypatch, width=360, mobile=True)
    page = context.new_page()
    quiet = Quiet(page)
    try:
        page.goto(f"{live_server.url}/smallstack/api/limits/")
        quiet.settle()
        got = page.evaluate(
            """() => {
                const bar = document.querySelector('.tab-bar'), tab = bar.querySelector('.tab-btn.active');
                const r = tab.getBoundingClientRect(), b = bar.getBoundingClientRect();
                return {scrolls: bar.scrollWidth > bar.clientWidth,
                        inView: r.left >= b.left - 0.5 && r.right <= b.right + 0.5,
                        cue: bar.classList.contains('is-more-start') || bar.classList.contains('is-more-end'),
                        mask: getComputedStyle(bar).maskImage, current: tab.getAttribute('aria-current')};
            }"""
        )
        assert got["scrolls"], got  # the case in question: four tabs don't fit 360
        assert got["inView"], f"the active tab is scrolled out of the bar: {got}"
        assert got["cue"] and got["mask"] != "none", f"nothing shows the bar scrolls: {got}"
        assert got["current"] == "page"
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


def test_a_keyboard_focused_tab_is_scrolled_clear_of_the_fade(live_server, monkeypatch):
    """G4-3: the bar scrolls the active tab into view on load; a tab reached with
    Tab then sat under the start fade (Health, the first stop on /api/limits/ at
    360) or past the end. Every tab stop is wholly in the bar and clear of a faded
    edge."""
    pw, browser, context, _ = _staff_page(live_server, monkeypatch, width=360, mobile=True)
    page = context.new_page()
    quiet = Quiet(page)
    try:
        page.goto(f"{live_server.url}/smallstack/api/limits/")
        quiet.settle()
        count = page.evaluate("() => document.querySelectorAll('.tab-bar .tab-btn').length")
        for _ in range(80):  # to the first tab stop in the bar
            page.keyboard.press("Tab")
            if page.evaluate("() => !!document.activeElement.closest('.tab-bar')"):
                break
        seen = []
        for _ in range(count):
            got = page.evaluate(
                """() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => {
                    const tab = document.activeElement, bar = tab.closest('.tab-bar');
                    if (!bar) return done(null);
                    const r = tab.getBoundingClientRect(), b = bar.getBoundingClientRect(), fade = 32;
                    const start = bar.classList.contains('is-more-start') ? fade : 0;
                    const end = bar.classList.contains('is-more-end') ? fade : 0;
                    done({tab: tab.textContent.trim(), left: r.left - b.left, right: b.right - r.right, start, end});
                })))"""
            )
            assert got is not None, f"Tab left the bar after {seen}"
            seen.append(got["tab"])
            assert got["left"] >= got["start"] - 1 and got["right"] >= got["end"] - 1, got
            page.keyboard.press("Tab")
        assert len(seen) == count, seen
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


def test_the_dataset_browse_page_fits_a_phone(live_server, monkeypatch):
    """G3-7 (eval 56): a date-range filter (select, from, to) was one row that
    didn't wrap, so /smallstack/datasets/browse/smallstack_api_tokens/ was 390px
    wide at 360."""
    from apps.smallstack.models import APIToken

    pw, browser, context, user = _staff_page(live_server, monkeypatch, width=360, mobile=True)
    APIToken.create_token(user, name="phone fit")
    page = context.new_page()
    quiet = Quiet(page)
    try:
        page.goto(f"{live_server.url}/smallstack/datasets/browse/smallstack_api_tokens/")
        quiet.settle()
        ranges = page.evaluate("() => document.querySelectorAll('.ds-range').length")
        width = page.evaluate("() => Math.max(document.scrollingElement.scrollWidth, window.innerWidth)")
        assert ranges >= 1  # the page draws the date-range filters this test is about
        assert width <= 360, f"the dataset browse page is {width}px wide at 360"
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


def test_a_long_group_name_fits_a_phone(live_server, monkeypatch):
    """Eval 56 G2-4 (AC-N): a group named with one long word made its Access
    page 708px wide at 360 (1843 with a 142-character name): on a phone the
    title band stacks into a column whose items size to their min-content,
    and the name had no break. The token page's and the consent page's group
    lists had the same overflow, and so did the group's *Add members* line."""
    from django.contrib.auth.models import Group

    pw, browser, context, user = _staff_page(live_server, monkeypatch, width=360, mobile=True)
    group = Group.objects.create(name="Fit" + "x" * 140)
    user.groups.add(group)
    page = context.new_page()
    quiet = Quiet(page)
    try:
        wide = {}
        for path in (f"/smallstack/access/groups/{group.pk}/", "/smallstack/tokens/create/"):
            page.goto(f"{live_server.url}{path}")
            quiet.settle()
            page.evaluate("document.querySelector('input[name=reach][value=groups]')?.click()")
            page.evaluate("document.querySelectorAll('main details').forEach(d => { d.open = true; })")  # Add members
            width = page.evaluate("() => Math.max(document.scrollingElement.scrollWidth, window.innerWidth)")
            title = page.evaluate("() => document.querySelector('main h1, main label')?.textContent || ''")
            if width > 360:
                wide[path] = width
            assert title, path
        assert not wide, f"wider than a 360px phone: {wide}"
        assert page.locator(f"label:has-text('{group.name}')").count()  # the name is shown, wrapped
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


#: Built-in pages with a title band and actions (T1-6).
BAND_PAGES = ["/smallstack/scheduler/", "/smallstack/tokens/", "/smallstack/access/", "/smallstack/backups/"]


@pytest.mark.parametrize("width", [1920, 2560])
def test_the_title_band_lines_up_with_the_body_on_a_wide_screen(live_server, monkeypatch, width):
    """Eval 56 T1-6 (carried 1201): the body stops at 1200px but the band's
    title and actions ran to the window's edge, so at 1920 the buttons sat
    ~430px right of the content. The band's content now ends where the body
    does; its background still runs the full width."""
    pw, browser, context, _ = _staff_page(live_server, monkeypatch, width=width, mobile=False)
    page = context.new_page()
    quiet = Quiet(page)
    try:
        off = {}
        for path in BAND_PAGES:
            page.goto(f"{live_server.url}{path}")
            quiet.settle()
            g = page.evaluate(
                """() => {
                  const band = document.querySelector('.page-header-bleed');
                  const main = document.querySelector('.main-content').getBoundingClientRect();
                  const body = document.querySelector('.content-wrapper').getBoundingClientRect();
                  let right = 0;
                  band.querySelectorAll('*').forEach(e => { const r = e.getBoundingClientRect();
                    if (r.width && r.height) right = Math.max(right, r.right); });
                  return {right, body: body.right, band: band.getBoundingClientRect().right, main: main.right};
                }"""
            )
            if not (g["body"] - 8 <= g["right"] <= g["body"]) or g["band"] != g["main"]:
                off[path] = g
        assert not off, off
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()


#: D2-1 (evaluation 56): a help popover opened near the right edge of a phone ran
#: past it (/smallstack/webhooks/ was 537px wide with it open). Every one on the
#: page is opened by its "?", plus one placed against the right edge, as a page
#: of an adopter's could.
HELP_POP_PAGES = ["/smallstack/webhooks/", "/smallstack/webhooks/endpoints/new/"]

_EDGE_POP = """() => {
  const wrap = document.createElement('div');
  wrap.style.textAlign = 'right';
  wrap.innerHTML = '<details class="help-pop" id="edge-pop"><summary aria-label="Help">?</summary>'
    + '<div class="help-pop-panel"><p>' + 'A long explainer. '.repeat(12) + '</p></div></details>';
  document.querySelector('main, .main-content, body').appendChild(wrap);
}"""

_CLOSE_ALL = "() => document.querySelectorAll('details.help-pop[open]').forEach(d => { d.open = false; })"
_OPEN_PARENTS = """p => {
  for (let d = p.parentElement.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
}"""


def test_a_help_popover_stays_on_a_phone_screen(live_server, monkeypatch):
    pw, browser, context, _ = _staff_page(live_server, monkeypatch, width=360, mobile=True)
    page = context.new_page()
    quiet = Quiet(page)
    try:
        bad, opened = {}, 0
        for path in HELP_POP_PAGES:
            page.goto(f"{live_server.url}{path}")
            quiet.settle()
            page.evaluate(_EDGE_POP)
            for i in range(page.locator("details.help-pop").count()):
                page.evaluate(_CLOSE_ALL)
                pop = page.locator("details.help-pop").nth(i)
                # One inside a collapsed section is opened the way a person would get to it.
                pop.evaluate(_OPEN_PARENTS)
                if not pop.locator("summary").is_visible():
                    continue  # in a closed dialog: not on screen to open
                pop.scroll_into_view_if_needed()
                # The keyboard opens it (the cookie banner can sit over a "?" low on a phone).
                pop.locator("summary").focus()
                page.keyboard.press("Enter")
                page.wait_for_timeout(50)
                box = pop.locator(".help-pop-panel").bounding_box()
                width = page.evaluate("() => Math.max(document.scrollingElement.scrollWidth, window.innerWidth)")
                opened += 1
                if box is None or box["x"] < 0 or box["x"] + box["width"] > 360 or width > 360:
                    bad[f"{path}#{i}"] = (box, width)
        assert opened >= 3, "the pages lost their help popovers"
        assert not bad, f"help panel off a 360px screen: {bad}"
    finally:
        quiet.stop()
        context.close()
        browser.close()
        pw.stop()
