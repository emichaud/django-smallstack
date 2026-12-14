"""Light-theme top bar text and the Sign Up button meet WCAG AA on every palette (main-review G6-4, D40).

On a light theme the bar is the palette's accent. The bar's text was white
on every palette (3.79:1 on orange, 3.88:1 on gold), and Sign Up was an
accent button on the accent bar (1.00:1: no visible button). Now orange and
gold draw the bar's text in their dark CTA colour, and on a light theme Sign
Up is inverted: the bar's text colour as its background, the bar's colour as
its text. Read from the stylesheets' tokens, so a palette change is checked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parents[1] / "static/smallstack/css"
PALETTES = ["django", "dark-blue", "purple", "orange", "high-contrast", "gold"]


def _block(css: str, selector: str) -> dict[str, str]:
    out: dict[str, str] = {}
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in [s.strip() for s in m.group(1).split(",")]:
            out.update(dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(2))))
    return out


def _light_tokens(palette: str) -> dict[str, str]:
    core = (CSS / "core.css").read_text()
    pal = (CSS / "palettes.css").read_text()
    tokens = _block(core, ":root")
    tokens.update(_block(pal, f'html[data-palette="{palette}"]'))
    tokens.update(_block(pal, f'html[data-palette="{palette}"]:not([data-theme="dark"])'))
    return tokens


def _resolve(tokens: dict[str, str], value: str) -> str:
    for _ in range(5):
        m = re.fullmatch(r"var\((--[\w-]+)\)", value.strip())
        if not m:
            return value.strip()
        value = tokens[m.group(1)]
    raise AssertionError(value)


def _ratio(a: str, b: str) -> float:
    def lum(hex_: str) -> float:
        h = hex_.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        chans = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in chans]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    x, y = lum(a), lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


@pytest.mark.parametrize("palette", PALETTES)
def test_light_bar_text_is_aa(palette) -> None:
    t = _light_tokens(palette)
    fg, bg = _resolve(t, t["--header-fg"]), _resolve(t, t["--header-bg"])
    assert _ratio(fg, bg) >= 4.5, (palette, fg, bg, round(_ratio(fg, bg), 2))


def test_light_sign_up_is_the_bar_inverted() -> None:
    theme = (CSS / "theme.css").read_text()
    rule = re.search(r'\[data-theme="light"\] \.topbar \.auth-link\.btn-primary\s*\{([^}]*)\}', theme)
    assert rule, "no light-theme Sign Up rule"
    assert "background-color: var(--header-fg)" in rule.group(1)
    assert "color: var(--header-bg)" in rule.group(1)


def _dark_tokens(palette: str) -> dict[str, str]:
    core = (CSS / "core.css").read_text()
    pal = (CSS / "palettes.css").read_text()
    tokens = _block(core, ":root")
    tokens.update(_block(core, '[data-theme="dark"]'))
    tokens.update(_block(pal, f'html[data-palette="{palette}"]'))
    tokens.update(_block(pal, f'html[data-palette="{palette}"][data-theme="dark"]'))
    return tokens


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("palette", PALETTES)
def test_the_focus_ring_on_the_bar_is_visible(palette, theme) -> None:
    """G8-2: the global ring is --primary, which on a light theme is the bar
    itself (1.00:1). On the bar it is the bar's text colour (>= 3:1, WCAG 1.4.11);
    inside the bar's dropdowns, on the card background, it stays the accent."""
    css = (CSS / "theme.css").read_text()
    assert re.search(r"\.topbar :focus-visible\s*\{\s*outline-color: var\(--header-fg\);", css)
    assert re.search(
        r"\.topbar :is\(\.user-dropdown, \.apps-dropdown, \.topbar-submenu, \.topbar-menu-panel\) :focus-visible\s*\{"
        r"\s*outline-color: var\(--primary\);",
        css,
    )
    t = _light_tokens(palette) if theme == "light" else _dark_tokens(palette)
    ring, bar = _resolve(t, t["--header-fg"]), _resolve(t, t["--header-bg"])
    assert _ratio(ring, bar) >= 3, (palette, theme, ring, bar, round(_ratio(ring, bar), 2))
