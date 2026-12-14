"""``.sr-only`` text counts as legible to Lighthouse (main-review T1-7 / PX-7).

Lighthouse's legible-font-size audit (under 12px fails; the page passes at 60%
legible) counts visually hidden text. ``.sr-only`` labels inherited the 10px of
the table cells they sit in, so the activity page was 52% legible at phone
width. ``.sr-only`` now sets its own size; it's clipped to 1px either way.
"""

from __future__ import annotations

import re
from pathlib import Path

CORE_CSS = Path(__file__).resolve().parents[1] / "static/smallstack/css/core.css"


def test_sr_only_text_has_a_legible_size_of_its_own():
    rule = re.search(r"^\.sr-only\s*\{([^}]*)\}", CORE_CSS.read_text(), re.M)
    assert rule, "no .sr-only rule in core.css"
    size = re.search(r"font-size:\s*(\d+(?:\.\d+)?)px\s*!important", rule.group(1))
    assert size and float(size.group(1)) >= 12, rule.group(1)
    # Still visually hidden.
    hidden = ("position: absolute", "width: 1px", "height: 1px", "overflow: hidden", "clip: rect(0, 0, 0, 0)")
    for declaration in hidden:
        assert declaration in rule.group(1)
