"""No single-column grid of a bare ``1fr`` in SmallStack's stylesheets (page-experience PX-1, PX-6).

``grid-template-columns: 1fr`` is ``minmax(auto, 1fr)``: the column is never
narrower than its widest unbreakable content (a nowrap line, a long path, a
file input, a row of buttons), so one such thing in a phone layout widened the
whole page and the browser zoomed out to fit it (help pages laid out 1,035px
wide at 360px). ``minmax(0, 1fr)`` lets the column be the screen's width.

The same goes for ``1fr !important``, ``repeat(1, 1fr)`` and the two-column
``1fr auto`` row (text beside a nowrap URL: the search results at 360px were
365-508px wide inside a 316px list, main-review T1-2, T1-5). Inline ``style=``
in SmallStack's templates is checked too.
"""

from __future__ import annotations

import re
from pathlib import Path

from apps.smallstack.template_hygiene import FRAMEWORK_APPS, framework_templates

ROOT = Path(__file__).resolve().parents[3]
_END = r"""\s*(?:!important\s*)?[;}"']"""
BARE = re.compile(
    rf"grid-template-columns:\s*(?:1fr{_END}|repeat\(\s*1\s*,\s*1fr\s*\){_END}|1fr\s+auto{_END})"
)


def test_the_pattern_catches_every_spelling() -> None:
    for bad in (
        "grid-template-columns: 1fr;",
        "grid-template-columns: 1fr }",
        "grid-template-columns: 1fr !important;",
        "grid-template-columns: repeat(1, 1fr);",
        "grid-template-columns:1fr auto;",
        'style="grid-template-columns: 1fr"',
    ):
        assert BARE.search(bad), bad
    for good in (
        "grid-template-columns: minmax(0, 1fr);",
        "grid-template-columns: minmax(0, 1fr) auto;",
        "grid-template-columns: 1fr 1fr;",
        "grid-template-columns: 1fr auto 1fr;",
        "grid-template-columns: repeat(2, 1fr);",
    ):
        assert not BARE.search(good), good


def test_no_bare_1fr_single_column_grids() -> None:
    found = []
    for app in sorted(FRAMEWORK_APPS):
        for path in (ROOT / "apps" / app / "static").glob("**/*.css"):
            if "vendor" in path.parts:
                continue
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if BARE.search(line):
                    found.append(f"{path.relative_to(ROOT)}:{n}")
    for path in framework_templates():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if BARE.search(line):
                found.append(f"{path.relative_to(ROOT)}:{n}")
    assert not found, "use grid-template-columns: minmax(0, 1fr) in: " + ", ".join(found)
