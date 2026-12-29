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
#: The least luminance ratio between a resting accent tone and its hover tone:
#: #60a5fa -> #93c5fd (blue dark) is 1.41, #fb923c -> #fdba74 (orange dark) 1.34.
#: A 1% nudge is about 1.02 and reads as no change.
HOVER_STEP = 1.3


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


def _framework_python() -> list[Path]:
    """SmallStack's own Python (not its tests or migrations): a StatsAccessory or
    format_html can carry a colour too (G5-3)."""
    files = [path for app in FRAMEWORK_APPS for path in ROOT.glob(f"apps/{app}/**/*.py")]
    return sorted(p for p in files if not {"tests", "migrations"} & set(p.relative_to(ROOT).parts))


#: The accent fill as a text colour, in any spelling: CSS (``color : var( --primary )``,
#: any case), a JS ``el.style.color = 'var(--primary)'`` or ``setProperty('color', …)``,
#: and a Python ``{"color": "var(--primary)"}`` (a StatsAccessory, G5-3).
_ACCENT_FILL_AS_TEXT = re.compile(
    r"(?:^|[^-\w])color[\"']?\s*[:=,]\s*[\"']?\s*var\(\s*--primary\s*[,)]",
    re.IGNORECASE,
)


def test_text_never_takes_the_accent_fill_colour() -> None:
    """Body text uses --primary-text; ``color: var(--primary)`` is the fill tone,
    under 4.5:1 as text on orange and gold light and purple dark. Read in the
    stylesheets, templates and scripts, and in SmallStack's Python (G5-3: the
    request log's "Last 24h" stat was 3.79:1 on orange light)."""
    offenders = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in [*_framework_files(".css", ".html", ".js"), *_framework_python()]
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if _ACCENT_FILL_AS_TEXT.search(line)
    ]
    assert not offenders, "Use color: var(--primary-text):\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    "line",
    [
        ".a { color: var(--primary); }",
        ".a { color : var(--primary); }",
        ".a { color: var( --primary ); }",
        ".a { color:var(--primary , #fff); }",
        ".a { COLOR: var(--primary); }",
        "el.style.color = 'var(--primary)';",
        "el.style.setProperty('color', 'var(--primary)');",
        '{"label": "Last 24h", "color": "var(--primary)"},',
        'style="color:var(--primary)"',
    ],
)
def test_the_fill_scan_reads_every_spelling(line) -> None:
    assert _ACCENT_FILL_AS_TEXT.search(line), line


@pytest.mark.parametrize(
    "line",
    [
        ".a { color: var(--primary-text); }",
        ".a { background-color: var(--primary); }",
        ".a { border-color: var(--primary); }",
        ".a { --link-color: var(--primary); }",
        ".a { color: var(--link-color, var(--primary)); }",
        ".a { accent-color: var(--primary); }",
    ],
)
def test_the_fill_scan_leaves_other_uses_alone(line) -> None:
    assert not _ACCENT_FILL_AS_TEXT.search(line), line


def test_no_link_pins_its_colour_inline() -> None:
    """An inline ``style="color: …"`` on an ``<a>`` outranks every ``:hover``, so
    the link never changes on hover (G5-1: the maintenance page's *Calendar
    view*, the empty state's *Clear them*). Links take the theme's link colours."""
    accent = r"var\(--(?:primary|primary-text|link-color|link-fg)\s*[,)]"
    inline = re.compile(r"<a\b[^>]*\sstyle=\"(?:[^\"]*[\s;])?color:\s*" + accent, re.S)
    offenders = [
        str(path.relative_to(ROOT))
        for path in _framework_files(".html")
        if "templates/email/" not in str(path) and inline.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "\n".join(offenders)


#: An ``<a …>`` start tag whose inline style sets text-decoration (any value).
_INLINE_LINK_DECORATION = re.compile(r"<a\b[^>]*\sstyle=\"(?:[^\"]*[\s;])?text-decoration(?:-line)?\s*:", re.S | re.I)


def test_no_link_pins_its_text_decoration_inline() -> None:
    """G6-2: an inline ``style="text-decoration: none"`` on an ``<a>`` outranks
    every ``:hover { text-decoration: underline }`` just as an inline colour
    outranks a hover colour: the scheduler's and webhooks' table links never
    changed on hover. The theme already rests links undecorated
    (theme.css's ``a:not(…)``), so the inline one did nothing else. Emails
    keep theirs: a mail client has no stylesheet."""
    offenders = [
        f"{path.relative_to(ROOT)}: {m.group(0)[:90]!r}"
        for path in _framework_files(".html")
        if "email" not in path.parts and not path.name.endswith("_email_html.html")
        for m in _INLINE_LINK_DECORATION.finditer(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize(
    "tag",
    [
        '<a href="x" style="text-decoration: none">',
        '<a href="x" style="color: var(--body-fg); text-decoration:none;">',
        '<a href="x"\n   style="font-size: 0.8rem;\n text-decoration: underline">',
        '<a class="y" STYLE="TEXT-DECORATION-LINE: none">',
    ],
)
def test_the_decoration_scan_reads_every_spelling(tag) -> None:
    assert _INLINE_LINK_DECORATION.search(tag), tag


@pytest.mark.parametrize(
    "tag",
    [
        '<a href="x" style="color: var(--body-fg)">',
        '<a href="x" data-style="text-decoration: none">',
        '<abbr style="text-decoration: none">',
        '<span style="text-decoration: none">',
    ],
)
def test_the_decoration_scan_leaves_other_markup_alone(tag) -> None:
    assert not _INLINE_LINK_DECORATION.search(tag), tag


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
    on :hover didn't change at all. G5-2: a link rests at --link-color (the global
    ``a:link`` outranks a single class), and --primary-text-hover was that colour
    on django, orange and gold dark and high-contrast light. So the hover tones
    step clearly (a luminance ratio of at least HOVER_STEP, not a 1% nudge) from
    both resting tones, and every one of them passes 4.5:1."""
    t = _tokens(palette, theme)
    rests = {name: _hex(t, name) for name in ("--primary-text", "--link-color")}
    hovers = {name: _hex(t, name) for name in ("--primary-text-hover", "--link-hover")}
    for hover_name, hover in hovers.items():
        for rest_name, rest in rests.items():
            step = _ratio(hover, rest)
            assert step >= HOVER_STEP, (palette, theme, hover_name, rest_name, hover, rest, round(step, 2))
    for name, colour in {**rests, **hovers}.items():
        for surface in ("--body-bg", "--card-bg", "--card-header-bg"):
            bg = _hex(t, surface)
            assert _ratio(colour, bg) >= 4.5, (palette, theme, name, surface, colour, bg, round(_ratio(colour, bg), 2))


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


_STATE = re.compile(r":(?:hover|focus-visible|focus-within|focus|active)\b|:not\(:disabled\)")
_COLOR = re.compile(r"(?:^|[;\s])color:\s*([^;]+?)\s*(?:;|$)")
#: Accent text at rest: equal to each other on 10 of 12 combos (a link rests at
#: --link-color, the global ``a:link`` rule). And its hover tones.
_ACCENT_REST = {"var(--primary-text)", "var(--link-color)", "var(--link-fg)"}
_ACCENT_HOVER = {"var(--primary-text-hover)", "var(--link-hover)"}


def _specificity(selector: str) -> tuple[int, int, int]:
    """CSS specificity, enough for SmallStack's selectors: :where() counts
    nothing, :is()/:not() count their first argument."""
    s = re.sub(r":where\((?:[^()]|\([^()]*\))*\)", "", selector)
    s = re.sub(r":(?:is|not)\(((?:[^()]|\([^()]*\))*)\)", lambda m: " " + m.group(1).split(",")[0], s)
    ids = len(re.findall(r"#[\w-]+", s))
    classes = len(re.findall(r"\.[\w-]+|\[[^\]]*\]|(?<!:):[\w-]+", s))
    rest = re.sub(r"#[\w-]+|\.[\w-]+|\[[^\]]*\]|::?[\w-]+", "", s)
    types = len(re.findall(r"(?:^|[\s>+~])[a-zA-Z][\w-]*", rest))
    return (ids, classes, types)


def _anchor_classes() -> set[str]:
    """Classes SmallStack puts on an ``<a>``: in its templates, in markup its
    Python and JS write, and the help renderer's heading permalink."""
    found: set[str] = set()
    for path in [*_framework_files(".html", ".js"), *_framework_python()]:
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"<a\b[^>]*?\bclass=\\?[\"']([^\"'\\]*)", text):
            found.update(c for c in m.group(1).split() if re.fullmatch(r"[\w-]+", c))
        found.update(re.findall(r"[\"']permalink_class[\"']:\s*[\"']([\w-]+)", text))
    return found


def _hover_rests(path: Path, anchors: set[str]):
    """(selector, hover colour, resting colour) for each :hover/:focus selector
    in ``path`` that sets a colour and whose resting colour can be read
    statically: the same selector's own rule (or its ``:link``/``:visited``, or
    its last compound's), else, for an ``<a>`` whose rule loses to the global
    ``a:link, a:visited`` (0,1,1), ``--link-color``."""
    css = re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S)
    rules = [(" ".join(sel.split()), body) for sel, body in _RULE.findall(css)]
    resting: dict[str, str] = {}
    for sel, body in rules:
        if colour := _COLOR.search(body):
            for part in (p.strip() for p in sel.split(",")):
                if not _STATE.search(part):
                    resting[part] = colour.group(1)
    for sel, body in rules:
        if not (colour := _COLOR.search(body)):
            continue
        for part in (p.strip() for p in sel.split(",")):
            if not re.search(r":(?:hover|focus)", part):
                continue
            base = " ".join(_STATE.sub("", part).split())
            subject = base.split(" ")[-1]
            names = [base, f"{base}:link", f"{base}:visited"]
            names += [f"a{base}:link", f"a{base}:visited"] if base.startswith(".") else []
            names += [subject] if subject != base else []
            found = max(((_specificity(n), n) for n in names if n in resting), default=None)
            is_anchor = bool(re.match(r"a(?![\w-])", subject) or set(re.findall(r"\.([\w-]+)", subject)) & anchors)
            hovered_itself = bool(re.search(r":(?:hover|focus)", part.split(" ")[-1]))
            if is_anchor and hovered_itself and (found is None or found[0] < (0, 1, 1)):
                rest = "var(--link-color)"
            elif found:
                rest = resting[found[1]]
            else:
                continue
            yield part, colour.group(1), rest


def test_an_accent_hover_differs_from_where_the_text_rests() -> None:
    """G5-1: C3 rewrote ``.ss-btn-link:hover { color: var(--primary) }`` to
    ``--primary-text``. The link rests at --link-color (``a:link`` outranks
    ``.ss-btn-link``), which is --primary-text on 10 of 12 combos, so it stopped
    changing on hover. Text resting at --primary-text or --link-color hovers to
    --primary-text-hover; text resting in another colour may hover to
    --primary-text."""
    anchors = _anchor_classes()
    offenders = []
    for path in _framework_files(".css"):
        for selector, hover, rest in _hover_rests(path, anchors):
            same = hover == rest or {hover, rest} <= _ACCENT_REST or {hover, rest} <= _ACCENT_HOVER
            if same and (hover in _ACCENT_REST or hover in _ACCENT_HOVER):
                offenders.append(f"{path.relative_to(ROOT)}: {selector} hovers to {hover}, rests at {rest}")
    assert not offenders, "the hover colour is the resting colour:\n" + "\n".join(offenders)


def test_the_hover_scan_sees_a_link_resting_at_the_link_colour() -> None:
    """The scan reads a single-class ``<a>`` as resting at --link-color, and a
    rule at (0,1,1) or above as resting at its own colour."""
    css = (
        ".x-link { color: var(--body-quiet-color); } .x-link:hover { color: var(--primary-text); }\n"
        "a.y-link { color: var(--body-fg); } a.y-link:hover { color: var(--primary-text); }\n"
        ".z-btn { color: var(--primary-text); } .z-btn:hover { color: var(--primary-text-hover); }\n"
    )
    path = ROOT / "apps/smallstack/tests/_hover_scan_probe.css"
    path.write_text(css)
    try:
        got = {sel: (hover, rest) for sel, hover, rest in _hover_rests(path, {"x-link"})}
    finally:
        path.unlink()
    assert got[".x-link:hover"] == ("var(--primary-text)", "var(--link-color)")
    assert got["a.y-link:hover"] == ("var(--primary-text)", "var(--body-fg)")
    assert got[".z-btn:hover"] == ("var(--primary-text-hover)", "var(--primary-text)")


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
