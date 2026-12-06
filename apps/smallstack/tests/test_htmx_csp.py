"""No template may need ``unsafe-eval``: SmallStack's CSP is ``script-src 'self'``.

htmx evaluates three things as JavaScript with ``Function()``: a trigger filter
(``hx-trigger="change[target.name !== 'x']"``), an ``hx-on`` handler, and a
``js:`` / ``javascript:`` value in ``hx-vals`` / ``hx-vars``. Under the CSP each
one throws an EvalError, and the failure is silent where it matters: a failed
trigger filter doesn't stop the trigger, so the request fires anyway
(evaluation 49, T2-6: the Make-a-metric modal redrew on every name edit and
pulled focus back to Name). Use a class with ``from:<selector>``, a custom
event raised from a static script, or JSON ``hx-vals`` instead.
"""

from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
TRIGGER = re.compile(r"""hx-trigger\s*=\s*(["'])(.*?)\1""", re.S)
HX_ON = re.compile(r"\shx-on(?::|-|\b)", re.I)
JS_VALS = re.compile(r"""hx-va(?:ls|rs)\s*=\s*(["'])\s*(?:js|javascript):""", re.I)


def _templates() -> list[Path]:
    found = []
    for base in [ROOT / "templates", *sorted((ROOT / "apps").glob("*/templates"))]:
        found.extend(p for p in base.rglob("*.html") if p.is_file())
    return found


def test_there_are_templates_to_check() -> None:
    assert len(_templates()) > 50


def test_no_template_uses_an_htmx_feature_that_needs_eval() -> None:
    problems = []
    for path in _templates():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT)
        for m in TRIGGER.finditer(text):
            # A filter is "[...]" after an event name; {% %} / {{ }} are template tags.
            spec = re.sub(r"\{[{%].*?[%}]\}", "", m.group(2))
            if "[" in spec:
                problems.append(f"{rel}: trigger filter in hx-trigger={m.group(2)!r}")
        if HX_ON.search(text):
            problems.append(f"{rel}: hx-on handler")
        if JS_VALS.search(text):
            problems.append(f"{rel}: js: in hx-vals/hx-vars")
    assert not problems, "These need unsafe-eval, which the CSP forbids:\n" + "\n".join(problems)
