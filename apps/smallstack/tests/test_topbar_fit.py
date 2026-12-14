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
