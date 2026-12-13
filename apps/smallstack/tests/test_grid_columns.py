"""No single-column grid of a bare ``1fr`` in SmallStack's stylesheets (page-experience PX-1, PX-6).

``grid-template-columns: 1fr`` is ``minmax(auto, 1fr)``: the column is never
narrower than its widest unbreakable content (a nowrap line, a long path, a
file input, a row of buttons), so one such thing in a phone layout widened the
whole page and the browser zoomed out to fit it (help pages laid out 1,035px
wide at 360px). ``minmax(0, 1fr)`` lets the column be the screen's width.
"""

from __future__ import annotations

import re
from pathlib import Path

from apps.smallstack.template_hygiene import FRAMEWORK_APPS

ROOT = Path(__file__).resolve().parents[3]
BARE = re.compile(r"grid-template-columns:\s*1fr\s*[;}]")


def test_no_bare_1fr_single_column_grids() -> None:
    found = []
    for app in sorted(FRAMEWORK_APPS):
        for path in (ROOT / "apps" / app / "static").glob("**/*.css"):
            if "vendor" in path.parts:
                continue
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if BARE.search(line):
                    found.append(f"{path.relative_to(ROOT)}:{n}")
    assert not found, "use grid-template-columns: minmax(0, 1fr) in: " + ", ".join(found)
