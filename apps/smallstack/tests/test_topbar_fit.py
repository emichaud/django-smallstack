"""With the topbar nav showing, the user menu stays on screen at 1280px (main-review T1-6).

A superuser's topbar (seven nav items, search, bell, theme, apps, user menu
with the account's name) was 1,325px wide at 1280 and the user menu sat 45px
off the right edge. Below 1440px, with the nav showing, the account name goes
(the avatar stays); below 1280px the search hint goes too. Measured with
puppeteer in the main-review probes (C3/topbar.cjs); this holds the rules.
"""

from __future__ import annotations

import re
from pathlib import Path

THEME_CSS = Path(__file__).resolve().parents[1] / "static/smallstack/css/theme.css"
NAV_SHOWN = re.escape(
    'body:is([data-sidebar-state="closed"], [data-sidebar-state="disabled"], .sidebar-closed, '
    '[data-topbar-nav="always"]):not([data-topbar-nav="hidden"])'
)


def _rule(max_width: int, target: str) -> bool:
    css = THEME_CSS.read_text()
    block = re.search(rf"@media \(max-width: {max_width}px\) \{{\s*{NAV_SHOWN} {target}\s*\{{\s*display: none;", css)
    return block is not None


def test_the_account_name_gives_way_below_1440_when_the_nav_shows():
    assert _rule(1439, r"\.user-menu-toggle \.user-name")


def test_the_search_hint_gives_way_below_1280_when_the_nav_shows():
    assert _rule(1279, r"\.omnibar-trigger :is\(\.omnibar-hint, \.omnibar-kbd\)")



def test_below_1280_the_topbar_nav_gives_way_to_the_sidebar_unless_it_is_disabled():
    """Round 3 (main-review T1-6, D24): below 1280px the sidebar carries the
    topbar nav's links (test_sidebar_carries_topbar_nav.py) and the topbar nav
    hides, except when the sidebar is disabled and the topbar nav is the only nav."""
    css = THEME_CSS.read_text()
    assert re.search(r"\.sidebar \.nav-topbar-item\s*\{\s*display: none;\s*\}", css)
    start = css.index("Below 1280px the topbar nav gives way to the sidebar")
    block = re.search(r"@media \(max-width: 1279px\) \{\s*(.*?)\n\}", css[start:], re.S)
    assert block
    body = block.group(1)
    assert re.search(
        r'body:not\(\[data-sidebar-state="disabled"\]\) \.topbar-nav-auto\s*\{\s*display: none;', body
    ), body
    assert re.search(r"\.sidebar \.nav-topbar-item\s*\{\s*display: block;", body), body


def test_no_rule_hides_the_site_name():
    """G3-1, D39: the site name is on every page, phones included (it used to be
    hidden at <=560px beside the brand mark, and up to 1279px after 977052e)."""
    css = THEME_CSS.read_text()
    hiding = []
    for match in re.finditer(r"([^{}]*)\{([^{}]*)\}", css):
        selector, declarations = match.group(1), match.group(2)
        if re.search(r"\.site-logo|\.brand-word\b", selector) and re.search(r"display:\s*none", declarations):
            hiding.append(" ".join(selector.split()))
    assert hiding == [], hiding


def test_the_site_name_gives_way_with_an_ellipsis():
    """D39: a long name (or a narrow phone) ends in an ellipsis instead of
    pushing the controls off the bar; on a phone the signed-in light/dark
    switch folds into the user menu."""
    css = THEME_CSS.read_text()
    rule = re.search(r"\.topbar \.site-logo \.brand-word\s*\{([^}]*)\}", css)
    assert rule and "text-overflow: ellipsis" in rule.group(1) and "overflow: hidden" in rule.group(1)
    assert re.search(r"\.topbar-left\s*\{\s*min-width: 0;", css)
    assert re.search(r"\.topbar-right\s*\{\s*flex-shrink: 0;", css)
    rest = css[css.index("The site name is on every page") :]
    phone = re.search(r"@media \(max-width: 560px\) \{(.*?)\n\}", rest, re.S)
    assert phone, "no phone block after the site-name rules"
    assert ".topbar-right:has(.user-menu-toggle) > .theme-toggle" in phone.group(1)


def test_a_bar_without_a_sidebar_moves_its_links_into_the_menu_below_1280():
    """D38, G6-1: the public header, and the admin bar with the sidebar
    disabled, overflowed between 769 and about 1,100-1,190px (Sign Up, or the
    user menu with Sign out, off-screen) and had no links at all on a phone."""
    css = THEME_CSS.read_text()
    start = css.index("--- Topbar Menu:")
    block = re.search(r"@media \(max-width: 1279px\) \{(.*?)\n\}", css[start:], re.S)
    assert block, "no 1279px block after the Topbar Menu rules"
    assert re.search(r"\.topbar-menu\s*\{\s*display: block;", block.group(1))
    assert re.search(
        r"\.topbar:has\(\.topbar-menu\) \.topbar-nav-auto\s*\{\s*display: none !important;", block.group(1)
    )
