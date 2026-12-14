"""The topbar Menu closes on Escape (focus back on its button) and on a click outside (main-review G6-2).

``<details class="topbar-menu">`` opens and closes without script; theme.js adds
what every other topbar dropdown does. Runs theme.js in node on a stub page.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from apps.smallstack import template_hygiene

THEME_JS = template_hygiene.REPO_ROOT / "apps/smallstack/static/smallstack/js/theme.js"

_HARNESS = r"""
const fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const noop = () => {};
const listeners = {};
let focused = null;
const el = (name, extra) => Object.assign({ name, focus() { focused = this; }, closest: () => null,
    classList: { add: noop, remove: noop, contains: () => false, toggle: noop }, dataset: {},
    getAttribute: () => null, setAttribute: noop, hasAttribute: () => false, removeAttribute: noop }, extra || {});
const summary = el('summary');
const link = el('link');
const page = el('page');
const menu = el('menu', { open: true, querySelector: (s) => (s === 'summary' ? summary : null),
                          contains: (n) => n === summary || n === link || n === menu });
const root = el('html');
const document = {
    readyState: 'complete', documentElement: root, body: root,
    get activeElement() { return focused; },
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector: () => null, getElementById: () => null,
    querySelectorAll: (sel) => (sel.includes('topbar-menu') ? (menu.open ? [menu] : []) : []),
};
const window = { SMALLSTACK: {}, addEventListener: noop,
                 matchMedia: () => ({ matches: false, addEventListener: noop }) };
const localStorage = { getItem: () => null, setItem: noop, removeItem: noop };
new Function('window', 'document', 'localStorage', 'htmx', 'requestAnimationFrame', code)(
    window, document, localStorage, undefined, noop);
const fire = (type, ev) => (listeners[type] || []).forEach(
    (fn) => fn(Object.assign({ preventDefault: noop, stopPropagation: noop }, ev)));
const out = {};
focused = link; fire('keydown', { key: 'Escape', target: link });
out.escape = { open: menu.open, focus: focused && focused.name };
menu.open = true; fire('click', { target: link });
out.clickInside = menu.open;
fire('click', { target: page });
out.clickOutside = menu.open;
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run theme.js")
def test_escape_and_an_outside_click_close_the_menu() -> None:
    result = subprocess.run(["node", "-e", _HARNESS, str(THEME_JS)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "escape": {"open": False, "focus": "summary"},
        "clickInside": True,
        "clickOutside": False,
    }
