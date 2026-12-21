"""Section tabs sit in a ``.tab-bar``, which scrolls sideways on a phone (page experience).

The API admin pages drew their tabs (``.tab-btn``) in a bespoke flex row with no
overflow: four tabs and their counts were 413px wide at a 360px viewport, and
the whole page, topbar and cookie banner included, scrolled sideways with them.
``.tab-bar`` (components.css) keeps the tabs in their own scroll box. The width
itself is measured in a real browser in test_browser_phone_fit.py (``make
ui-test``).
"""

from __future__ import annotations

import re

from apps.smallstack import template_hygiene


def test_every_template_with_tabs_puts_them_in_a_tab_bar() -> None:
    loose = []
    for path in template_hygiene.framework_templates():
        text = path.read_text()
        if re.search(r'class="tab-btn(?![\w-])', text) and not re.search(r'class="tab-bar(?![\w-])', text):
            loose.append(str(path.relative_to(template_hygiene.REPO_ROOT)))
    assert loose == [], f"tabs outside a .tab-bar (they widen the page on a phone): {loose}"


def test_the_api_and_mcp_admin_tabs_render_in_a_tab_bar(admin_client) -> None:
    for url in ("/smallstack/api/", "/smallstack/mcp/"):
        html = admin_client.get(url, SERVER_NAME="localhost").content.decode()
        bar = re.search(r'<nav class="tab-bar"[^>]*>(.*?)</nav>', html, re.S)
        assert bar is not None, url
        assert bar.group(1).count('class="tab-btn') >= 3, url
