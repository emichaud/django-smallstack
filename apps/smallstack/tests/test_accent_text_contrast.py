"""Accent-coloured text and controls meet WCAG AA on every palette, both themes
(evaluation 56: T4-8, T4-10, T4-13).

- ``--primary-text`` is the accent as body-size text (links, info badges, a
  token's "limited to groups" badge). ``--primary`` stays the accent fill; on
  orange and gold light and purple dark it is under 4.5:1 as text on the page.
- ``--link-color`` / ``--link-fg`` reach 4.5:1 on the body and card surfaces.
- ``--sidebar-active-fg`` on ``--sidebar-active-bg`` (the active nav pill).
- ``--btn-primary-fg`` on ``--primary`` (the OAuth consent page's Allow).
- ``--body-medium-color`` (admin's bare h3/h4 colour, #444) in dark mode.
- Hover states (G3-3, G3-6): ``--primary-text-hover`` differs from
  ``--primary-text`` and passes 4.5:1, and ``--btn-primary-fg`` passes on
  ``--btn-primary-hover-bg``.
Read from the stylesheets' tokens, so a palette change is checked.

The source scans read SmallStack's own apps and files only
(``template_hygiene.FRAMEWORK_APPS``), not a project's: a fork's own
``color: var(--primary)`` is its to move (UPGRADING.md, G3-4).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.smallstack.template_hygiene import FRAMEWORK_APPS, FRAMEWORK_ROOT_TEMPLATES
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


def _framework_files(*suffixes: str) -> list[Path]:
    """SmallStack's own stylesheets and templates: its bundled apps, its root
    templates (email, legal) and static/smallstack. A project's apps/website,
    templates/website, static/website and its own apps aren't read."""
    globs = [f"apps/{app}/{kind}/**/*" for app in FRAMEWORK_APPS for kind in ("static", "templates")]
    globs += [f"templates/{d}/**/*" for d in FRAMEWORK_ROOT_TEMPLATES] + ["static/smallstack/**/*"]
    return sorted({path for glob in globs for path in ROOT.glob(glob) if path.suffix in suffixes and path.is_file()})


def test_text_never_takes_the_accent_fill_colour() -> None:
    """Body text uses --primary-text; ``color: var(--primary)`` is the fill tone,
    under 4.5:1 as text on orange and gold light and purple dark."""
    pattern = re.compile(r"(^|[^-\w])color:\s*var\(--primary[,)]")
    offenders = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in _framework_files(".css", ".html")
        for n, line in enumerate(path.read_text().splitlines(), start=1)
        if pattern.search(line)
    ]
    assert not offenders, "Use color: var(--primary-text):\n" + "\n".join(offenders)


def test_the_scan_leaves_a_projects_own_files_alone() -> None:
    """G3-4: a fork's own apps (smallstack_web's portfolio, testlab) and
    apps/website aren't SmallStack's, so the scan doesn't fail a fork's suite
    on files upstream never shipped."""
    scanned = {path.relative_to(ROOT).parts[:2] for path in _framework_files(".css", ".html")}
    assert ("apps", "smallstack") in scanned and ("apps", "dashboards") in scanned
    assert ("apps", "website") not in scanned
    assert not any(parts[0] == "templates" and parts[1] == "website" for parts in scanned)
    assert "website" not in FRAMEWORK_APPS


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("palette", PALETTES)
def test_accent_text_hover_is_distinct_and_aa(palette, theme) -> None:
    """G3-3: on orange and gold light and purple and dark-blue dark, --primary-text
    was set to the palette's --primary-hover, so a link going to --primary-hover
    on :hover didn't change at all."""
    t = _tokens(palette, theme)
    text, hover = _hex(t, "--primary-text"), _hex(t, "--primary-text-hover")
    assert text.lower() != hover.lower(), (palette, theme, "hover == resting", text)
    for surface in ("--body-bg", "--card-bg", "--card-header-bg"):
        bg = _hex(t, surface)
        assert _ratio(hover, bg) >= 4.5, (palette, theme, surface, hover, bg, round(_ratio(hover, bg), 2))


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("palette", PALETTES)
def test_primary_button_hover_text_is_aa(palette, theme) -> None:
    """G3-6: .btn-primary:hover was the dark CTA text on --primary-hover, 3.4:1 on
    orange light and 3.5:1 on gold light. The hover fill still differs from rest."""
    t = _tokens(palette, theme)
    fg, bg, rest = _hex(t, "--btn-primary-fg"), _hex(t, "--btn-primary-hover-bg"), _hex(t, "--primary")
    assert _ratio(fg, bg) >= 4.5, (palette, theme, fg, bg, round(_ratio(fg, bg), 2))
    assert bg.lower() != rest.lower(), (palette, theme, "hover fill == resting fill", bg)


_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def test_hover_rules_use_the_hover_tokens() -> None:
    """A :hover that colours text takes --primary-text-hover, and a :hover fill
    behind --btn-primary-fg takes --btn-primary-hover-bg; --primary-hover is the
    fill's own hover tone, the resting text on four palettes (G3-3, G3-6)."""
    offenders = []
    for path in _framework_files(".css"):
        css = re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S)
        for selector, body in _RULE.findall(css):
            if ":hover" not in selector:
                continue
            if re.search(r"(^|[;\s])color:\s*var\(--primary-hover[,)]", body):
                offenders.append(f"{path.relative_to(ROOT)}: {selector.strip()} (text)")
            if "--btn-primary-fg" in body and re.search(r"background(-color)?:\s*var\(--primary-hover[,)]", body):
                offenders.append(f"{path.relative_to(ROOT)}: {selector.strip()} (fill)")
    assert not offenders, "\n".join(offenders)


def test_the_theme_docs_say_never_the_fill_colour_for_text() -> None:
    """G3-2: a blanket ``var(--primary)`` → ``var(--primary-text)`` replace made the
    read-first skill say "Write `color: var(--primary-text)`, never `color:
    var(--primary-text)`". No doc may name the same thing on both sides of a "never"."""
    same = re.compile(r"`([^`\n]+)`[^`\n]{0,40}\bnever\b[^`\n]{0,20}`\1`")
    docs = [*ROOT.glob("docs/skills/*.md"), *ROOT.glob("apps/*/docs/**/*.md"), *ROOT.glob("apps/help/content/**/*.md")]
    offenders = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in docs
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if same.search(line)
    ]
    assert not offenders, "a 'never' that names the same thing on both sides:\n" + "\n".join(offenders)
    skill = (ROOT / "docs/skills/modern-dark-theme.md").read_text(encoding="utf-8")
    assert "never `color: var(--primary)`" in skill
    assert "--primary-text-hover" in skill and "--btn-primary-hover-bg" in skill


def test_a_link_styled_as_a_primary_button_changes_on_hover() -> None:
    """``a.btn-primary:link`` (0,2,1) outranks ``.btn-primary:hover`` (0,2,0), so an
    ``<a class="btn-primary">`` (the blog console's *Add post*) kept its resting
    fill on hover. The hover rule names ``a.btn-primary:hover`` too."""
    source = (ROOT / "apps/smallstack/static/smallstack/css/components.css").read_text()
    css = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    hovers = [body for sel, body in _RULE.findall(css) if "a.btn-primary:hover" in {s.strip() for s in sel.split(",")}]
    assert hovers and "--btn-primary-hover-bg" in hovers[0], "no a.btn-primary:hover rule with the hover fill"
