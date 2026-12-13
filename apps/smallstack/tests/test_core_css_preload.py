"""Pages that link theme.css preload core.css (page-experience PX-4).

theme.css pulls the design tokens in with ``@import url("core.css")``, so
without a preload the browser only starts fetching core.css once theme.css has
arrived: one extra round trip before first paint, about 0.7 s on slow 4G.
"""

from __future__ import annotations

import re
from pathlib import Path

from apps.smallstack.template_hygiene import FRAMEWORK_APPS

ROOT = Path(__file__).resolve().parents[3]
THEME_LINK = '<link rel="stylesheet" href="{% static \'smallstack/css/theme.css\' %}">'
CORE_PRELOAD = '<link rel="preload" as="style" href="{% static \'smallstack/css/core.css\' %}">'


def test_theme_css_still_imports_core_css() -> None:
    """The preload only helps while theme.css imports this exact file."""
    theme = (ROOT / "apps/smallstack/static/smallstack/css/theme.css").read_text()
    assert re.search(r'^@import url\("core\.css"\);', theme, re.M)


def test_every_template_linking_theme_css_preloads_core_css() -> None:
    missing = []
    for app in sorted(FRAMEWORK_APPS):
        for path in (ROOT / "apps" / app).glob("templates/**/*.html"):
            html = path.read_text()
            if THEME_LINK in html and CORE_PRELOAD not in html.split(THEME_LINK)[0]:
                missing.append(str(path.relative_to(ROOT)))
    assert not missing, "preload core.css before linking theme.css in: " + ", ".join(missing)
