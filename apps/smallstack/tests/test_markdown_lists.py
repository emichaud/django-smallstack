"""Lists render the way people (and chat models) write them.

Downstream-reported (v0.39.0): ``render_markdown`` turned ``"Next come:\\n- A\\n- B"``
into one paragraph with the dashes in it, and merged a bulleted list followed by
a numbered one into a single bulleted list. Both are stock Python-Markdown, and
both are how chat answers, blog posts and runbook pages are written.
``ListsExtension`` (sane_lists + a preprocessor) fixes them, and nested lists
indented to their parent's text (2 or 3 spaces, as GitHub takes them), which
came out flattened. The help renderer uses the same extension.
"""

from __future__ import annotations

import pytest

from apps.help.utils import render_markdown as render_help
from apps.smallstack.transforms import render_markdown


def _html(text: str) -> str:
    return render_markdown(text, toc=False)["html"].replace("\n", "")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Next come:\n- A\n- B", "<p>Next come:</p><ul><li>A</li><li>B</li></ul>"),
        ("Steps:\n1. one\n2. two", "<p>Steps:</p><ol><li>one</li><li>two</li></ol>"),
        ("- A\n- B\n\n1. one\n2. two", "<ul><li>A</li><li>B</li></ul><ol><li>one</li><li>two</li></ol>"),
        ("1. Pick:\n   - X\n   - Y\n2. Next", "<ol><li>Pick:<ul><li>X</li><li>Y</li></ul></li><li>Next</li></ol>"),
        ("- A\n  - B\n    - C\n- D", "<ul><li>A<ul><li>B<ul><li>C</li></ul></li></ul></li><li>D</li></ul>"),
        ("3. three\n4. four", '<ol start="3"><li>three</li><li>four</li></ol>'),
    ],
    ids=["bullets-after-paragraph", "numbers-after-paragraph", "two-lists", "gfm-nested", "two-space-nested", "start"],
)
def test_lists_render_as_written(source: str, expected: str) -> None:
    assert _html(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # Only a bullet or "1." starts a list mid-paragraph (CommonMark's rule).
        ("It shipped in\n2026. Then more.", "<p>It shipped in\n2026. Then more.</p>"),
        # Code stays code: fenced, and indented after a blank line.
        ("Text:\n```\n- not a list\n```", "<p>Text:</p>\n<pre><code>- not a list\n</code></pre>"),
        ("Run:\n\n    - not a list\n", "<p>Run:</p>\n<pre><code>- not a list\n</code></pre>"),
        # A list already nested at 4 spaces is left as written.
        ("- A\n    - B\n- C", "<ul>\n<li>A<ul>\n<li>B</li>\n</ul>\n</li>\n<li>C</li>\n</ul>"),
        # A tight list stays tight; a loose one stays loose, code inside an item stays code.
        ("- A\n  more A\n- B", "<ul>\n<li>A\n  more A</li>\n<li>B</li>\n</ul>"),
        (
            "- A\n\n        code\n\n- B",
            "<ul>\n<li>\n<p>A</p>\n<pre><code>code\n</code></pre>\n</li>\n<li>\n<p>B</p>\n</li>\n</ul>",
        ),
    ],
    ids=["prose-number", "fenced", "indented-code", "four-space-nest", "continuation", "code-in-item"],
)
def test_what_is_not_a_new_list_is_left_alone(source: str, expected: str) -> None:
    assert render_markdown(source, toc=False)["html"] == expected


def test_a_nested_list_after_a_paragraph_inside_an_item() -> None:
    source = "1. First\n\n   More about it:\n   - X\n   - Y\n2. Second"
    html = _html(source)
    assert "<p>More about it:</p><ul><li>X</li><li>Y</li></ul>" in html
    assert "- X" not in html


def test_the_help_renderer_takes_lists_the_same_way() -> None:
    html = render_help("Next come:\n- A\n- B", anchors=False)["html"].replace("\n", "")
    assert html == "<p>Next come:</p><ul><li>A</li><li>B</li></ul>"


def test_hardening_still_applies() -> None:
    """The extension runs after raw HTML is refused, never re-admitting it."""
    html = _html("Next:\n- <script>alert(1)</script>\n- [x](javascript:alert(1))")
    assert "<script>" not in html and "javascript:" not in html
    assert "<li>&lt;script&gt;" in html
