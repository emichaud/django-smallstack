"""Every ``--group "NAME"`` a bundled doc shows names a group SmallStack ships.

cli-reference.md showed ``create_api_token alice --group "Blog editor"``; no
such group exists, so the line failed verbatim with ``No such group`` (T4-1,
evaluation 56). Placeholders like ``"<group>"`` are skipped.
"""

from __future__ import annotations

import re
from pathlib import Path

from apps.access.registry import declared_groups

_ROOT = Path(__file__).resolve().parents[3]
_GROUP_ARG = re.compile(r'--group\s+"([^"<>]+)"')


def _docs() -> list[Path]:
    patterns = ("apps/*/docs/**/*.md", "apps/*/content/**/*.md", "docs/**/*.md", "*.md")
    return [p for pattern in patterns for p in _ROOT.glob(pattern)]


def test_doc_group_examples_name_a_bundled_group() -> None:
    shipped = {spec.name for spec in declared_groups()}
    assert "Blog writer" in shipped
    seen, offenders = 0, []
    for path in _docs():
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            for name in _GROUP_ARG.findall(line):
                seen += 1
                if name not in shipped:
                    offenders.append(f"{path.relative_to(_ROOT)}:{number}: --group \"{name}\"")
    assert seen, "no --group examples found; the pattern or the doc paths moved"
    assert not offenders, "Docs name groups SmallStack doesn't ship:\n" + "\n".join(offenders)
