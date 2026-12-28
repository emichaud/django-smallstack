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
