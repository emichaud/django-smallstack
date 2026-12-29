"""Image-only links are marked, so only they skip the prose hover underline
(evaluation 56 G6-3).

G5-5 kept the hover underline off a prose link whose only element child is an
image (``:has(> img:only-child)``), but ``:only-child`` ignores text nodes, so
``[Read more ![i](…)](…)`` lost its underline too. Both markdown renderers now
put ``media-link`` on a link that holds images and nothing else, and theme.css
exempts that class (and heading permalinks) instead.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.help.utils import render_markdown as render_help
from apps.smallstack.transforms import MEDIA_LINK_CLASS, render_markdown

THEME = Path(__file__).resolve().parents[1] / "static" / "smallstack" / "css" / "theme.css"


def _render_runbook(text: str) -> str:
    return render_markdown(text, toc=False)["html"]


def _render_help(text: str) -> str:
    return render_help(text)["html"]


RENDERERS = [_render_runbook, _render_help]


def _link(html: str, href: str) -> str:
    match = re.search(r'<a\b[^>]*href="' + re.escape(href) + r'"[^>]*>', html)
    assert match, (href, html)
    return match.group(0)


@pytest.mark.parametrize("render", RENDERERS)
@pytest.mark.parametrize(
    "markdown",
    [
        "[![logo](/static/brand/smallstack-logo.svg)](https://example.com/x)",
        "See [![a](/a.png) ![b](/b.png)](https://example.com/x) here.",
    ],
)
def test_an_image_only_link_is_marked(render, markdown) -> None:
    assert MEDIA_LINK_CLASS in _link(render(markdown), "https://example.com/x")


@pytest.mark.parametrize("render", RENDERERS)
@pytest.mark.parametrize(
    "markdown",
    [
        "[Read more ![i](/static/brand/smallstack-logo.svg)](https://example.com/x)",
        "[![i](/static/brand/smallstack-logo.svg) then text](https://example.com/x)",
        "[*emphasis* ![i](/i.png)](https://example.com/x)",
        "[plain text](https://example.com/x)",
    ],
)
def test_a_link_with_text_is_not_marked(render, markdown) -> None:
    assert MEDIA_LINK_CLASS not in _link(render(markdown), "https://example.com/x")


def test_the_underline_exemption_names_the_class_not_only_child() -> None:
    """The exemption keys on what the renderer knows (no text), not on
    ``:only-child``, which can't see text."""
    css = THEME.read_text(encoding="utf-8")
    assert ":only-child" not in css
    assert f".{MEDIA_LINK_CLASS}" in css


# -- evaluation 56 round 2 (H2-5): raw-HTML image-only links in a help page are marked too ------


@pytest.mark.parametrize(
    "markdown",
    [
        '<a href="https://example.com/x"><img src="/x.png" alt="logo"></a>',
        'Inline <a href="https://example.com/x"><img src="/x.png" alt="l"> <img src="/y.png" alt="m"></a> here.',
        '<a href="https://example.com/x">\n  <svg viewBox="0 0 1 1"><path d="M0 0"/></svg>\n</a>',
    ],
)
def test_a_raw_html_image_only_link_is_marked(markdown) -> None:
    assert MEDIA_LINK_CLASS in _link(_render_help(markdown), "https://example.com/x")


def test_a_raw_html_link_keeps_its_own_class() -> None:
    link = _link(
        _render_help('<a class="btn" href="https://example.com/x"><img src="/x.png" alt="l"></a>'),
        "https://example.com/x",
    )
    assert f'class="btn {MEDIA_LINK_CLASS}"' in link and link.count("class=") == 1


@pytest.mark.parametrize(
    "markdown",
    [
        '<a href="https://example.com/x">Read <img src="/x.png" alt="l"></a>',
        '<a href="https://example.com/x"><img src="/x.png" alt="l"> more</a>',
        '<a href="https://example.com/x">text only</a>',
    ],
)
def test_a_raw_html_link_with_text_is_not_marked(markdown) -> None:
    assert MEDIA_LINK_CLASS not in _link(_render_help(markdown), "https://example.com/x")


def test_raw_html_in_code_and_in_untrusted_markdown_is_left_alone() -> None:
    raw = '<a href="https://example.com/x"><img src="/x.png" alt="l"></a>'
    assert MEDIA_LINK_CLASS not in _render_help(f"```html\n{raw}\n```")
    assert MEDIA_LINK_CLASS not in _render_runbook(raw)  # escaped as text there


# -- evaluation 56 round 2 (H3-2): the raw-HTML link is read with the HTML parser, not regexes ---


def test_a_data_class_attribute_is_left_alone() -> None:
    link = _link(
        _render_help('<a href="https://example.com/x" data-class="z"><img src="/x.png" alt="l"></a>'),
        "https://example.com/x",
    )
    assert 'data-class="z"' in link
    assert f' class="{MEDIA_LINK_CLASS}"' in link


def test_the_real_class_is_marked_when_a_data_class_comes_first() -> None:
    link = _link(
        _render_help('<a data-class="z" class="real" href="https://example.com/x"><img src="/x.png" alt="l"></a>'),
        "https://example.com/x",
    )
    assert 'data-class="z"' in link
    assert f'class="real {MEDIA_LINK_CLASS}"' in link


@pytest.mark.parametrize(
    "markdown",
    [
        '<a href="https://example.com/x" title="a > b"><img src="/x.png" alt="l"></a>',
        '<a href="https://example.com/x"><img src="/x.png" alt="<b>"></a>',
        '<a href="https://example.com/x"><picture><source srcset="/x.webp"><img src="/x.png" alt="l"></picture></a>',
        "<A HREF='https://example.com/x' CLASS='q'>\n  <IMG SRC='/x.png' ALT='l'/>\n</A>",
    ],
)
def test_links_the_regex_missed_are_marked(markdown) -> None:
    html = _render_help(markdown)
    assert MEDIA_LINK_CLASS in _link(html, "https://example.com/x"), html


def test_a_picture_link_with_text_is_not_marked() -> None:
    html = _render_help('<a href="https://example.com/x"><picture><img src="/x.png" alt="l"></picture> more</a>')
    assert MEDIA_LINK_CLASS not in _link(html, "https://example.com/x")
