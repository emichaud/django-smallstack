"""The light/dark toggle saves a signed-in user's choice, and first paint reads it.

``theme.js`` saves the toggle to the profile only when ``config.js`` carries
``data-theme-url`` / ``data-palette-url``. Without them it changes this
browser's copy alone, and on the next load the profile's older choice wins, so
the toggle flips back. A downstream theme built from the theming guide had
exactly that, because the guide's setup left the URLs out. These tests hold the
shipped shell, every template that loads ``config.js`` and every documented
base template to the full setup, and check ``theme-init.js``'s order (profile,
then this browser, then dark) by running it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from django.urls import reverse

from apps.smallstack import template_hygiene

REPO = template_hygiene.REPO_ROOT
THEME_INIT = REPO / "apps/smallstack/static/smallstack/js/theme-init.js"

_CONFIG_TAG = re.compile(r"<script\b[^>]*smallstack/js/config\.js[^>]*>", re.S)
_INIT_TAG = re.compile(r"<script\b[^>]*smallstack/js/theme-init\.js[^>]*>", re.S)
_HTML_FENCE = re.compile(r"```html\n(.*?)```", re.S)


def _doc_files() -> list[Path]:
    roots = [REPO / "docs", *(REPO / "apps").glob("*/docs"), REPO / "apps/help/content"]
    return sorted(p for root in roots if root.is_dir() for p in root.rglob("*.md"))


@pytest.mark.django_db
def test_the_shipped_shell_saves_and_paints_the_profile_theme(client, django_user_model):
    user = django_user_model.objects.create_user("lighty", password="x")
    user.profile.theme_preference = "light"
    user.profile.color_palette = "orange"
    user.profile.save()
    client.force_login(user)
    html = client.get(reverse("profile")).content.decode()

    config = _CONFIG_TAG.search(html)
    assert config, "the page loads no config.js"
    assert f'data-theme-url="{reverse("theme_preference")}"' in config.group(0)
    assert f'data-palette-url="{reverse("palette_preference")}"' in config.group(0)

    init = _INIT_TAG.search(html)
    assert init, "the page loads no theme-init.js"
    assert 'data-user-theme="light"' in init.group(0)
    assert 'data-user-palette="orange"' in init.group(0)


def test_every_template_that_loads_config_js_passes_the_save_urls():
    offenders = []
    for path in template_hygiene.project_templates():
        for tag in _CONFIG_TAG.findall(path.read_text(errors="replace")):
            if "data-theme-url=" not in tag or "data-palette-url=" not in tag:
                offenders.append(str(path.relative_to(REPO)))
    assert not offenders, "config.js without data-theme-url / data-palette-url (the toggle won't save):\n" + "\n".join(
        offenders
    )


def test_documented_base_templates_use_the_saving_setup():
    """A base template in the docs gets copied; it must be one that saves."""
    offenders = []
    for path in _doc_files():
        text = path.read_text(errors="replace")
        rel = path.relative_to(REPO)
        if "window.SMALLSTACK = {" in text:
            offenders.append(f"{rel}: an inline window.SMALLSTACK block (the CSP refuses it; use config.js)")
        for block in _HTML_FENCE.findall(text):
            if "<html" not in block or "smallstack/js/theme.js" not in block:
                continue
            config = _CONFIG_TAG.search(block)
            if not config or "data-theme-url=" not in config.group(0) or "data-palette-url=" not in config.group(0):
                offenders.append(f"{rel}: a base template whose config.js lacks the save URLs")
            if not _INIT_TAG.search(block):
                offenders.append(f"{rel}: a base template without theme-init.js")
    assert not offenders, "\n".join(offenders)


_HARNESS = r"""
const fs = require('fs');
const [src, casesJson] = process.argv.slice(1);
const code = fs.readFileSync(src, 'utf8');
const out = [];
for (const c of JSON.parse(casesJson)) {
    const attrs = {};
    const root = { setAttribute: (k, v) => { attrs[k] = v; }, classList: { add() {} } };
    const storage = c.storage === null
        ? { getItem() { throw new Error('blocked'); } }
        : { getItem: (k) => (k in c.storage ? c.storage[k] : null), removeItem: (k) => { delete c.storage[k]; } };
    new Function('document', 'localStorage', code)(
        { documentElement: root, currentScript: { dataset: c.dataset } }, storage);
    out.push([attrs['data-theme'], attrs['data-palette']]);
}
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run theme-init.js")
def test_theme_init_paints_the_profile_choice_first():
    site = {"palette": "purple", "defaultPalette": "django"}
    stored_dark = {"smallstack-theme": "dark", "smallstack-palette": "gold", "smallstack-palette-chosen": "1"}
    # What every page load stored before main-review T1-4: not a choice, so dropped.
    pinned = {"smallstack-theme": "dark", "smallstack-palette": "django"}
    cases = [
        # (dataset, storage) -> (theme, palette)
        ({**site, "userTheme": "light", "userPalette": "orange"}, stored_dark, ["light", "orange"]),
        ({**site, "userTheme": "light", "userPalette": "orange"}, {}, ["light", "orange"]),
        ({**site, "userTheme": "light"}, None, ["light", "purple"]),
        ({**site, "userTheme": "", "userPalette": ""}, {"smallstack-theme": "light"}, ["light", "purple"]),
        (site, stored_dark, ["dark", "gold"]),
        (site, {}, ["dark", "purple"]),
        ({"defaultPalette": "django"}, None, ["dark", "django"]),
        (site, pinned, ["dark", "purple"]),
        ({**site, "userTheme": "", "userPalette": ""}, pinned, ["dark", "purple"]),
    ]
    payload = [{"dataset": d, "storage": s} for d, s, _ in cases]
    result = subprocess.run(
        ["node", "-e", _HARNESS, str(THEME_INIT), json.dumps(payload)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(result.stdout) == [want for _, _, want in cases]


THEME_JS = REPO / "apps/smallstack/static/smallstack/js/theme.js"

# Runs theme.js against a stub page: <html> with the attributes theme-init.js
# left, window.SMALLSTACK as config.js sets it (or none, as on the sign-in
# pages), and a localStorage. Clicks a palette swatch when the case says so.
_THEME_JS_HARNESS = r"""
const fs = require('fs');
const [src, casesJson] = process.argv.slice(1);
const code = fs.readFileSync(src, 'utf8');
const out = [];
for (const c of JSON.parse(casesJson)) {
    const attrs = Object.assign({}, c.html);
    const store = Object.assign({}, c.storage);
    const noop = () => {};
    // Swatches: the case's list (c.swatches), else one for the swatch it clicks.
    const values = c.swatches || (c.click !== null && c.click !== undefined ? [c.click] : []);
    const swatches = values.map((p) => {
        const cls = new Set();
        return { dataset: { palette: p }, cls,
                 classList: { add: (k) => cls.add(k), remove: (k) => cls.delete(k) },
                 addEventListener(type, fn) { this.onclick = fn; } };
    });
    const root = { getAttribute: (k) => (k in attrs ? attrs[k] : null), setAttribute: (k, v) => { attrs[k] = v; },
                   hasAttribute: (k) => k in attrs, removeAttribute: (k) => { delete attrs[k]; },
                   dataset: {}, classList: { add: noop, remove: noop, contains: () => false, toggle: noop } };
    const document = {
        readyState: 'complete', documentElement: root, body: root,
        addEventListener: noop, querySelector: () => null,
        getElementById: (id) => (c.inputs && id in c.inputs ? c.inputs[id] : null),
        querySelectorAll: (sel) => (sel.includes('palette-swatch') ? swatches : []),
    };
    const window = { SMALLSTACK: c.config, matchMedia: () => ({ matches: false, addEventListener: noop }),
                     addEventListener: noop, innerWidth: 1280 };
    const localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); },
                           removeItem: (k) => { delete store[k]; } };
    new Function('window', 'document', 'localStorage', 'htmx', 'requestAnimationFrame', code)(
        window, document, localStorage, undefined, noop);
    if (c.click !== null && c.click !== undefined) {
        const target = swatches.find((sw) => sw.dataset.palette === c.click);
        target.onclick.call(target, { preventDefault: noop });
    }
    const active = swatches.filter((sw) => sw.cls.has('active')).map((sw) => sw.dataset.palette);
    out.push(c.swatches ? [attrs['data-palette'], store['smallstack-palette'] || null, active]
             : c.inputs ? [attrs['data-palette'], c.inputs.id_color_palette.value, c.inputs.id_theme_preference.value]
             : [attrs['data-palette'], store['smallstack-palette'] || null]);
}
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run theme.js")
def test_theme_js_stores_a_palette_only_when_one_is_chosen():
    """main-review T1-4: the sign-in pages load theme.js without config.js, so it
    fell back to 'django' and stored it; every later page showed django instead
    of the site's palette. Every page load stored the palette showing, too."""
    signed_in = {"isAuthenticated": True, "userPalette": None, "colorPalette": "purple", "urls": {}}
    chosen = {"smallstack-palette": "orange", "smallstack-palette-chosen": "1"}
    cases = [
        # (config, <html> attrs, storage, click) -> (data-palette, stored palette)
        (None, {"data-palette": "purple"}, {}, None, ["purple", None]),  # sign-in page
        (signed_in, {"data-palette": "purple"}, {}, None, ["purple", None]),
        (signed_in, {"data-palette": "purple"}, {"smallstack-palette": "django"}, None, ["purple", "django"]),
        (None, {"data-palette": "purple"}, chosen, None, ["orange", "orange"]),
        (None, {"data-palette": "purple"}, {}, "blue", ["blue", "blue"]),
    ]
    assert _run_theme_js(cases) == [want for *_, want in cases]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run theme.js")
def test_profile_form_keeps_no_palette_choice_as_none():
    """main-review G1-6: on the profile edit page theme.js wrote the palette
    showing (the site's) into the form's hidden color_palette input on load, so
    saving the form unchanged stored it, and a later change of the site's
    palette no longer reached that user. Only a pick changes the inputs."""
    signed_in = {
        "isAuthenticated": True,
        "userPalette": None,
        "userTheme": "dark",
        "colorPalette": "purple",
        "urls": {},
    }

    def form(palette, theme):
        return {"id_color_palette": {"value": palette}, "id_theme_preference": {"value": theme}}

    cases = [
        # (config, <html> attrs, storage, click, inputs) -> (data-palette, palette input, theme input)
        (signed_in, {"data-palette": "purple"}, {}, None, form("", "dark"), ["purple", "", "dark"]),
        (
            {**signed_in, "userPalette": "orange"},
            {"data-palette": "orange"},
            {},
            None,
            form("orange", "dark"),
            ["orange", "orange", "dark"],
        ),
        (signed_in, {"data-palette": "purple"}, {"smallstack-theme": "light"}, None, form("", "dark"), ["purple", "", "dark"]),  # noqa: E501
        (signed_in, {"data-palette": "purple"}, {}, "blue", form("", "dark"), ["blue", "blue", "dark"]),
    ]
    assert _run_theme_js(cases) == [want for *_, want in cases]


def _run_theme_js(cases: list) -> list:
    payload = [
        {
            "config": c[0],
            "html": c[1],
            "storage": c[2],
            "click": c[3],
            "inputs": c[4] if len(c) == 6 and isinstance(c[4], dict) else None,
            "swatches": c[4] if len(c) == 6 and isinstance(c[4], list) else None,
        }
        for c in cases
    ]
    result = subprocess.run(
        ["node", "-e", _THEME_JS_HARNESS, str(THEME_JS), json.dumps(payload)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run theme.js")
def test_site_default_is_a_choice_and_marked_when_nothing_was_picked():
    """main-review G3-7: once a palette was picked there was no way back to
    following the site's, and the site palette's swatch showed as picked for
    someone who never chose one. A "Site default" swatch (data-palette="")
    stores no palette, and is the one marked when none was picked."""
    swatches = ["", "django", "orange", "purple"]
    # Swatches live in the user menu and the profile page, which load config.js.
    anon = {"isAuthenticated": False, "userPalette": None, "colorPalette": "purple", "sitePalette": "purple"}
    signed_in = {**anon, "isAuthenticated": True}
    chose_orange = {**signed_in, "userPalette": "orange", "colorPalette": "orange"}
    stored_orange = {"smallstack-palette": "orange", "smallstack-palette-chosen": "1"}
    cases = [
        # (config, <html> attrs, storage, click, swatches) -> (data-palette, stored palette, active swatches)
        (anon, {"data-palette": "purple"}, {}, None, swatches, ["purple", None, [""]]),
        (signed_in, {"data-palette": "purple"}, {}, None, swatches, ["purple", None, [""]]),
        (chose_orange, {"data-palette": "orange"}, {}, None, swatches, ["orange", None, ["orange"]]),
        (anon, {"data-palette": "orange"}, stored_orange, None, swatches, ["orange", "orange", ["orange"]]),
        # Back to the site's palette: nothing stored, the site's palette shows.
        (anon, {"data-palette": "orange"}, stored_orange, "", swatches, ["purple", None, [""]]),
        (chose_orange, {"data-palette": "orange"}, {}, "", swatches, ["purple", None, [""]]),
    ]
    assert _run_theme_js(cases) == [want for *_, want in cases]
