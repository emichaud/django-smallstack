"""Accent links and primary buttons change on hover, on every palette, in a real browser.

Opt-in (``make ui-test``). Evaluation 56 G3-3: on orange and gold light and
purple and blue dark, ``--primary-text`` is the palette's ``--primary-hover``, so
a link going to ``--primary-hover`` on hover didn't change at all, and the
global ``text-decoration: none`` (theme.css, matching Django admin's (1,1,2)
rule) swallowed any hover underline. G3-6: a primary button's hover text was
3.4:1 on orange light; and an ``<a class="btn-primary">`` kept its resting fill.
"""

from __future__ import annotations

import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.tests.browser_support import Quiet

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

PALETTES = ("django", "dark-blue", "purple", "orange", "high-contrast", "gold")
COMBOS = [(p, t) for p in PALETTES for t in ("light", "dark")]

STYLE = """e => { const s = getComputedStyle(e); return [s.color, s.textDecorationLine, s.backgroundColor]; }"""
RATIO = """e => {
  const rgb = c => c.match(/[\\d.]+/g).slice(0, 3).map(Number);
  const lum = v => { const f = x => { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); };
                     return 0.2126 * f(v[0]) + 0.7152 * f(v[1]) + 0.0722 * f(v[2]); };
  const s = getComputedStyle(e), a = lum(rgb(s.color)), b = lum(rgb(s.backgroundColor));
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}"""


def _hover_states(page, selector):
    """{(palette, theme): (resting, hovered)} for the first ``selector`` on the page."""
    states = {}
    el = page.locator(selector).first
    assert el.count(), f"no {selector} on {page.url}"
    for palette, theme in COMBOS:
        page.evaluate(
            "([p, t]) => { document.documentElement.setAttribute('data-palette', p);"
            " document.documentElement.setAttribute('data-theme', t); }",
            [palette, theme],
        )
        page.mouse.move(0, 0)
        page.wait_for_timeout(450)  # the theme's colour transition
        rest = el.evaluate(STYLE)
        el.hover()
        page.wait_for_timeout(300)
        states[(palette, theme)] = (rest, el.evaluate(STYLE), el.evaluate(RATIO))
    return states


@pytest.fixture
def staff_page(live_server, monkeypatch):
    monkeypatch.setitem(os.environ, "DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    client = Client()
    client.force_login(get_user_model().objects.create_superuser("hover-ui", password="x"))
    session = client.cookies["sessionid"].value
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
        context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = context.new_page()
        try:
            yield page, live_server.url, browser
        finally:
            context.close()
            browser.close()


def test_prose_and_sign_in_links_change_on_hover(staff_page):
    page, base, browser = staff_page
    failures = []
    page.goto(base + "/smallstack/help/smallstack/cli-reference/")
    Quiet(page).settle()
    for combo, (rest, hover, _) in _hover_states(page, ".markdown-body p a[href]").items():
        if rest[:2] == hover[:2]:
            failures.append(("help link", combo, rest))
    anon = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")  # signed out
    try:
        login = anon.new_page()
        login.goto(base + "/smallstack/accounts/login/")
        for combo, (rest, hover, _) in _hover_states(login, ".auth-footer-links a").items():
            if rest[:2] == hover[:2]:
                failures.append(("login footer", combo, rest))
    finally:
        anon.close()
    assert not failures, f"no hover change: {failures}"


def test_a_primary_button_link_changes_on_hover_and_stays_aa(staff_page):
    page, base, _ = staff_page
    page.goto(base + "/smallstack/blog/")
    Quiet(page).settle()
    failures = []
    for combo, (rest, hover, ratio) in _hover_states(page, "main a.btn-primary").items():
        if rest[2] == hover[2]:
            failures.append((combo, "fill unchanged", rest[2]))
        if ratio < 4.5:
            failures.append((combo, "hover text", round(ratio, 2)))
    assert not failures, failures


def test_links_that_rest_at_the_link_colour_change_on_hover(staff_page):
    """G5-1, G5-2: a one-class ``<a>`` rests at --link-color (``a:link`` outranks
    its class), so a hover to --primary-text (its colour on 10 of 12 combos) or a
    --primary-text-hover equal to --link-color (4 combos) showed nothing."""
    page, base, _ = staff_page
    failures = []
    for path, selector in [
        ("/", ".ss-btn-link"),
        ("/", ".ss-next-link"),
        ("/smallstack/help/smallstack/cli-reference/", ".help-back-link"),
    ]:
        page.goto(base + path)
        Quiet(page).settle()
        page.evaluate("document.getElementById('cookie-banner')?.remove()")  # it covers the sidebar's foot
        for combo, (rest, hover, _) in _hover_states(page, selector).items():
            if rest[0] == hover[0]:
                failures.append((path, selector, combo, rest[0]))
    assert not failures, f"no hover change: {failures}"


def test_a_heading_permalink_does_not_underline_on_hover(staff_page):
    """G5-5: the prose-link underline reached the help pages' ¶."""
    page, base, _ = staff_page
    page.goto(base + "/smallstack/help/smallstack/cli-reference/")
    Quiet(page).settle()
    page.evaluate("document.getElementById('cookie-banner')?.remove()")
    link = page.locator(".markdown-body .header-link").first
    page.locator(".markdown-body h2").first.hover()
    link.hover()
    page.wait_for_timeout(300)
    assert link.evaluate(STYLE)[1] == "none"
    prose = page.locator(".markdown-body p a[href]").first
    prose.hover()
    page.wait_for_timeout(300)
    assert prose.evaluate(STYLE)[1] == "underline"


def test_a_plain_table_link_changes_colour_and_underlines_on_hover(staff_page):
    """G6-2: no table link changed on hover on any palette. The table-link
    ``:hover`` underline (0,2,2) lost to theme.css's ``a:not(…) { text-decoration:
    none }`` (1,1,2), table links had no hover colour, and the scheduler's and
    webhooks' links also carried an inline ``text-decoration: none``. Now a
    plain table link steps to --primary-text-hover and underlines."""
    from apps.scheduler.models import ScheduledJob

    page, base, _ = staff_page
    assert ScheduledJob.objects.exists(), "the scheduler syncs its bundled jobs"
    failures = []
    for path in ("/smallstack/scheduler/", "/smallstack/api/endpoints/"):
        page.goto(base + path)
        Quiet(page).settle()
        page.evaluate("document.getElementById('cookie-banner')?.remove()")
        for combo, (rest, hover, ratio) in _hover_states(page, "main table a[href]:not([class])").items():
            if rest[0] == hover[0]:
                failures.append((path, combo, "colour unchanged", rest[0]))
            if hover[1] != "underline":
                failures.append((path, combo, "no underline", hover[1]))
    assert not failures, failures


def test_a_link_with_text_and_an_image_underlines_but_an_image_only_link_does_not(staff_page):
    """G6-3: the image-only exemption (``:has(> img:only-child)``) also took the
    underline off ``[Read more ![i](…)](…)``: ``:only-child`` ignores text. The
    renderer marks image-only links ``.media-link`` and only those are exempt."""
    from apps.runbook import service
    from apps.runbook.models import Runbook, Section

    page, base, _ = staff_page
    owner = get_user_model().objects.get(username="hover-ui")
    runbook = Runbook.objects.create(slug="hover-rb", name="Hover RB", owner=owner, is_public=True)
    section = Section.objects.create(runbook=runbook, slug="ops", name="Ops")
    logo = "/static/brand/smallstack-logo.svg"
    service.put_document(
        runbook,
        "links",
        title="Links",
        section=section,
        actor=owner,
        body=f"# Links\n\n[Read more ![i]({logo})](https://example.com/b)\n\n[![logo]({logo})](https://example.com/c)\n",
    )
    page.goto(f"{base}/smallstack/runbook/hover-rb/read/")
    Quiet(page).settle()
    page.evaluate("document.getElementById('cookie-banner')?.remove()")
    seen = {}
    for href in ("https://example.com/b", "https://example.com/c"):
        link = page.locator(f".runbook-content a[href='{href}']").first
        link.scroll_into_view_if_needed()
        link.hover()
        page.wait_for_timeout(300)
        seen[href] = link.evaluate(STYLE)[1]
        page.mouse.move(0, 0)
    assert seen == {"https://example.com/b": "underline", "https://example.com/c": "none"}, seen


def test_a_classed_table_link_opted_in_changes_on_hover_and_keeps_its_resting_look(staff_page):
    """D2-2: a sort header (datasets' ``th-link``) and a library row's name
    (``lib-name``) kept their class's look on hover, which was none: the theme's
    ``a:not(…)`` rule swallows the underline and the classes set no hover colour.
    They opt in with ``.table-link``: a colour step and an underline on hover,
    resting as before (no underline; the header in its own colour)."""
    from apps.dashboards.models import Dashboard, Metric

    page, base, _ = staff_page
    owner = get_user_model().objects.get(username="hover-ui")
    Metric.objects.create(name="Hover metric", key="hover_metric", dataset="smallstack_users", created_by=owner)
    Dashboard.objects.create(name="Hover board", slug="hover-board", owner=owner)
    failures = []
    for path, selector in (
        ("/smallstack/datasets/browse/smallstack_users/", "main table a.th-link"),
        ("/smallstack/dashboards/metrics/", "main table a.lib-name"),
        ("/smallstack/dashboards/boards/", "main table a.lib-name"),
    ):
        page.goto(base + path)
        Quiet(page).settle()
        page.evaluate("document.getElementById('cookie-banner')?.remove()")
        for combo, (rest, hover, _) in _hover_states(page, selector).items():
            if rest[1] != "none":
                failures.append((path, combo, "underlined at rest", rest[1]))
            if rest[0] == hover[0]:
                failures.append((path, combo, "colour unchanged", rest[0]))
            if hover[1] != "underline":
                failures.append((path, combo, "no underline", hover[1]))
    assert not failures, failures
