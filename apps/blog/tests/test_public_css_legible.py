"""The public blog's text is at least 12px (main-review G12-1).

Lighthouse's mobile legible-font-size audit fails a page where under 60% of the
text is 12px or more. Once a blog had posts, /blog/ scored 56.3%: the footer,
section labels, post meta and channel counts in public.css were 10-11.5px.
The root size is 14px (theme.css), so 0.86rem is the smallest that passes.
"""

from __future__ import annotations

import re
from pathlib import Path

PUBLIC_CSS = Path(__file__).resolve().parents[1] / "static/blog/public.css"
ROOT_PX = 14  # html { font-size: 14px } in smallstack/css/theme.css


def test_no_public_blog_text_under_12px() -> None:
    small = []
    for n, line in enumerate(PUBLIC_CSS.read_text().splitlines(), 1):
        for value, unit in re.findall(r"font-size:\s*([0-9.]+)(rem|px)", line):
            px = float(value) * (ROOT_PX if unit == "rem" else 1)
            if px < 12:
                small.append(f"public.css:{n} {value}{unit} = {px:.2f}px")
    assert not small, "under 12px: " + ", ".join(small)
