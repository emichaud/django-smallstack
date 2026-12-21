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


# --- Code fences inside list items (main-review T4-1) -------------------------


def test_a_fence_in_a_numbered_step_is_code_and_its_comments_no_headings() -> None:
    """The kamal-deployment step: a ``# comment`` after a blank line inside the
    fence was re-indented into the item and read as an ``<h1>``."""
    source = (
        "4. **Kamal** on your machine:\n   ```bash\n   # macOS\n   brew install kamal\n\n"
        "   # Or via Ruby gem\n   gem install kamal\n   ```\n5. Next\n"
    )
    rendered = render_markdown(source)
    assert rendered["toc_tokens"] == []
    assert "<h1" not in rendered["html"]
    assert _html(source) == (
        '<ol start="4"><li><strong>Kamal</strong> on your machine:    <pre><code class="language-bash">'
        "# macOSbrew install kamal# Or via Ruby gemgem install kamal</code></pre></li><li>Next</li></ol>"
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A loose item: the code is a block of its own after the item's paragraph.
        (
            "1. First\n\n   More:\n   ```\n   x\n   ```\n   after\n2. Second",
            "<ol><li><p>First</p><p>More:</p><pre><code>x</code></pre><p>after</p></li><li><p>Second</p></li></ol>",
        ),
        # Indentation inside the fence is kept, relative to the fence.
        (
            "- Add:\n  ```python\n  class A:\n      def f(self):\n          pass\n  ```\n- B",
            '<ul><li>Add:    <pre><code class="language-python">class A:    def f(self):        pass'
            "</code></pre></li><li>B</li></ul>",
        ),
        # Nested: a fence in a nested item, list markers inside the code stay code.
        (
            "- a\n  - n\n    ```\n    - not an item\n    ```\n- b",
            "<ul><li>a<ul><li>n    <pre><code>- not an item</code></pre></li></ul></li><li>b</li></ul>",
        ),
        # A fence that never closes is left as written.
        ("- a\n  ```\n  never closed\n- b", "<ul><li>a  ```  never closed</li><li>b</li></ul>"),
    ],
    ids=["loose-item", "indent-kept", "nested", "unclosed"],
)
def test_a_fence_inside_an_item(source: str, expected: str) -> None:
    assert _html(source) == expected


def test_the_help_renderer_takes_a_fence_in_an_item() -> None:
    rendered = render_help("1. Run:\n   ```bash\n   # a comment\n\n   # another\n   make\n   ```\n", anchors=False)
    assert rendered["toc_tokens"] == []
    assert '<pre><code class="language-bash"># a comment\n\n# another\nmake\n</code></pre>' in rendered["html"]


# --- A bulleted list and a numbered one, no blank line (main-review T4-2) -------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("- a\n- b\n1. one\n2. two", "<ul><li>a</li><li>b</li></ul><ol><li>one</li><li>two</li></ol>"),
        ("1. one\n2. two\n- a\n- b", "<ol><li>one</li><li>two</li></ol><ul><li>a</li><li>b</li></ul>"),
        (
            "Do:\n- a\n- b\n\nThen:\n1. one\n2. two",
            "<p>Do:</p><ul><li>a</li><li>b</li></ul><p>Then:</p><ol><li>one</li><li>two</li></ol>",
        ),
        # Nested: two lists in one item (the blank line between them makes the
        # outer list loose in Python-Markdown, as a blank line typed there would).
        (
            "1. a\n   - x\n   1. y\n2. b",
            "<ol><li><p>a</p><ul><li>x</li></ul><ol><li>y</li></ol></li><li><p>b</p></li></ol>",
        ),
    ],
    ids=["bullets-then-numbers", "numbers-then-bullets", "after-paragraphs", "nested"],
)
def test_a_list_of_the_other_kind_straight_after_is_a_second_list(source: str, expected: str) -> None:
    assert _html(source) == expected
