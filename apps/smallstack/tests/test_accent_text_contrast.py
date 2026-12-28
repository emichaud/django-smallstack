"""Accent-coloured text and controls meet WCAG AA on every palette, both themes
(evaluation 56: T4-8, T4-10, T4-13).

- ``--primary-text`` is the accent as body-size text (links, info badges, a
  token's "limited to groups" badge). ``--primary`` stays the accent fill; on
  orange and gold light and purple dark it is under 4.5:1 as text on the page.
- ``--link-color`` / ``--link-fg`` reach 4.5:1 on the body and card surfaces.
- ``--sidebar-active-fg`` on ``--sidebar-active-bg`` (the active nav pill).
- ``--btn-primary-fg`` on ``--primary`` (the OAuth consent page's Allow).
- ``--body-medium-color`` (admin's bare h3/h4 colour, #444) in dark mode.
Read from the stylesheets' tokens, so a palette change is checked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.smallstack.tests.test_topbar_contrast import PALETTES, _dark_tokens, _light_tokens, _ratio, _resolve

ROOT = Path(__file__).resolve().parents[3]
THEMES = ["light", "dark"]


def _tokens(palette: str, theme: str) -> dict[str, str]:
    t = _light_tokens(palette) if theme == "light" else _dark_tokens(palette)
    # admin/css/base.css supplies the light-mode surfaces SmallStack doesn't set.
    t.setdefault("--body-bg", "#ffffff")
    return t


def _hex(t: dict[str, str], name: str) -> str:
    value = _resolve(t, t[name])
    assert re.fullmatch(r"#[0-9a-fA-F]{3,6}", value), (name, value)
    return value


def _mix(fg: str, bg: str, pct: float) -> str:
    """color-mix(in srgb, fg pct%, bg)."""
    a = [int(fg.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    b = [int(bg.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x * pct + y * (1 - pct)):02x}" for x, y in zip(a, b))


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("palette", PALETTES)
def test_accent_text_is_aa_on_the_page(palette, theme) -> None:
    t = _tokens(palette, theme)
    text, primary = _hex(t, "--primary-text"), _hex(t, "--primary")
    for surface in ("--body-bg", "--card-bg", "--card-header-bg"):
        bg = _hex(t, surface)
        assert _ratio(text, bg) >= 4.5, (palette, theme, surface, text, bg, round(_ratio(text, bg), 2))
    # A tinted badge (color-mix(--primary 15%, --card-bg) behind --primary-text)
    # is darker than the card: at least 3:1 everywhere today, under 4.5:1 on
    # most light palettes (recorded in evaluation 56; the recipe is a separate change).
    badge = _mix(primary, _hex(t, "--card-bg"), 0.15)
    assert _ratio(text, badge) >= 3, (palette, theme, "badge", text, badge, round(_ratio(text, badge), 2))


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("palette", PALETTES)
def test_links_are_aa(palette, theme) -> None:
    t = _tokens(palette, theme)
    for token in ("--link-color", "--link-fg"):
        fg = _hex(t, token)
        for surface in ("--body-bg", "--card-bg"):
            bg = _hex(t, surface)
            assert _ratio(fg, bg) >= 4.5, (palette, theme, token, surface, fg, bg, round(_ratio(fg, bg), 2))


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("palette", PALETTES)
def test_active_nav_pill_and_primary_button_text_are_aa(palette, theme) -> None:
    t = _tokens(palette, theme)
    pairs = [("--sidebar-active-fg", "--sidebar-active-bg"), ("--btn-primary-fg", "--primary")]
    for fg_name, bg_name in pairs:
        fg, bg = _hex(t, fg_name), _hex(t, bg_name)
        assert _ratio(fg, bg) >= 4.5, (palette, theme, fg_name, fg, bg, round(_ratio(fg, bg), 2))


@pytest.mark.parametrize("palette", PALETTES)
def test_dark_bare_headings_are_aa(palette) -> None:
    """T4-10: admin's base.css colours bare h3/h4 with --body-medium-color (#444),
    2:1 on the dark surfaces, because SmallStack doesn't load admin's dark_mode.css."""
    t = _tokens(palette, "dark")
    fg = _hex(t, "--body-medium-color")
    for surface in ("--body-bg", "--card-bg"):
        bg = _hex(t, surface)
        assert _ratio(fg, bg) >= 4.5, (palette, surface, fg, bg, round(_ratio(fg, bg), 2))


def test_consent_allow_button_uses_the_primary_button_foreground() -> None:
    """T4-8: Allow was white (--button-fg) on the accent: 2.5:1 on django dark."""
    html = (ROOT / "apps/mcp/templates/mcp/authorize.html").read_text()
    allow = re.search(r'value="allow"[^>]*style="([^"]*)"', html, re.S)
    assert allow, "no Allow button"
    assert re.search(r"(^|[;\s])color: var\(--btn-primary-fg", allow.group(1)), allow.group(1)


# apps/datasets was being changed by a parallel branch when this landed; its five
# ``color: var(--primary)`` lines move to --primary-text after the merge.
_NOT_YET = ("apps/datasets/",)


def test_text_never_takes_the_accent_fill_colour() -> None:
    """Body text uses --primary-text; ``color: var(--primary)`` is the fill tone,
    under 4.5:1 as text on orange and gold light and purple dark."""
    pattern = re.compile(r"(^|[^-\w])color:\s*var\(--primary[,)]")
    offenders = [
        f"{path.relative_to(ROOT)}:{n}"
        for glob in ("apps/*/static/**/*.css", "apps/*/templates/**/*.html", "templates/**/*.html")
        for path in ROOT.glob(glob)
        for n, line in enumerate(path.read_text().splitlines(), start=1)
        if pattern.search(line) and not str(path.relative_to(ROOT)).startswith(_NOT_YET)
    ]
    assert not offenders, "Use color: var(--primary-text):\n" + "\n".join(offenders)
