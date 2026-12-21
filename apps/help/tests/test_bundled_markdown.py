"""Every bundled doc renders its headings and code blocks as written.

A code fence inside a list item (``4. Install:`` followed by an indented
fence) was never code: ``fenced_code`` only takes fences at
column 0. In 0.39.x the list preprocessor also re-indented the fence's lines,
so a ``# comment`` in it became an ``<h1>`` and the help page's "On this page"
nested every later section under it (main-review T4-1, kamal-deployment and
database-sqlite). A fence in a blockquote, or a line starting with ``<group>``
that opened a raw HTML block, broke pages the same quiet way.

This renders every bundled markdown file through the help renderer and holds
it to its source: as many headings as the source has ``#`` lines outside code,
a ``<pre>`` for every fence, and no fence left in the text.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.help.utils import render_markdown
from apps.smallstack.transforms import split_frontmatter

_REPO = Path(__file__).resolve().parents[3]
_PATTERNS = ("apps/*/docs/**/*.md", "apps/*/content/**/*.md", "docs/**/*.md")
_DOCS = sorted({path for pattern in _PATTERNS for path in _REPO.glob(pattern)})

# A fence at any indent (in a list item), or in a blockquote.
_FENCE = re.compile(r"^ *(?:> ?)*(`{3,}|~{3,})")
_ATX = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
_CODE = re.compile(r"<pre\b.*?</pre>|<code>.*?</code>", re.S)


def _source_counts(markdown: str) -> tuple[int, int]:
    """(fenced blocks, ``#`` headings outside them) in *markdown*."""
    fences = headings = 0
    fence = ""
    for line in markdown.splitlines():
        opening = _FENCE.match(line)
        if fence:
            if opening and re.sub(r"^[ >]*", "", line).strip() == fence:
                fence = ""
            continue
        if opening:
            fence = opening.group(1)
            fences += 1
        elif _ATX.match(line):
            headings += 1
    return fences, headings


def test_the_scan_finds_the_bundled_docs() -> None:
    assert len(_DOCS) > 100


@pytest.mark.parametrize("path", _DOCS, ids=[str(p.relative_to(_REPO)) for p in _DOCS])
def test_a_bundled_doc_renders_its_headings_and_code_as_written(path: Path) -> None:
    _, body = split_frontmatter(path.read_text(encoding="utf-8"))
    html = render_markdown(body)["html"]
    fences, headings = _source_counts(body)

    rendered_headings = re.findall(r"<h[1-6][\s>].*?</h[1-6]>", html, re.S)
    assert len(rendered_headings) == headings, (
        f"{headings} headings in the source, {len(rendered_headings)} rendered: "
        "a code comment read as a heading, or raw HTML swallowing the page"
    )
    assert html.count("<pre") >= fences, f"{fences} code fences, {html.count('<pre')} code blocks rendered"
    stray = re.findall(r".{0,40}(?:`{3,}|~{3,}).{0,40}", _CODE.sub("", html))
    assert not stray, f"a fence rendered as text: {stray[:3]}"
