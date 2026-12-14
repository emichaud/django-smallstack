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
    block = re.search(r"@media \(max-width: 1279px\) \{\s*(.*?)\n\}", css, re.S)
    assert block
    body = block.group(1)
    assert re.search(
        r'body:not\(\[data-sidebar-state="disabled"\]\) \.topbar-nav-auto\s*\{\s*display: none;', body
    ), body
    assert re.search(r"\.sidebar \.nav-topbar-item\s*\{\s*display: block;", body), body


def test_the_site_name_is_hidden_only_on_phones_beside_the_brand_mark():
    """G3-1: 977052e hid the wordmark up to 1279px, on pages without a sidebar
    too (the public home lost its name and home link). The only rule hiding it
    is the phone one, where the brand mark (which opens the sidebar) stays."""
    css = THEME_CSS.read_text()
    hiding = []
    for match in re.finditer(r"([^{}]*)\{([^{}]*)\}", css):
        selector, declarations = match.group(1), match.group(2)
        if re.search(r"\.site-logo|\.brand-word\b", selector) and "display: none" in declarations:
            hiding.append(" ".join(selector.split()))
    assert hiding == [".sidebar-toggle ~ .site-logo .brand-word"], hiding
