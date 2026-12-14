"""Find an element in rendered HTML by its tag and one of its classes.

Tests that match exact markup (``'<nav class="topbar-nav-auto"'``) fail as soon
as a project adds a class of its own to a template it owns, though the page
works. Match the class as a token instead, with any other classes and
attributes around it.
"""

from __future__ import annotations

import re


def start_tag(html: str, tag: str, cls: str) -> re.Match[str] | None:
    """The first ``<tag ...>`` whose ``class`` holds ``cls``, or None."""
    for m in re.finditer(rf"<{tag}\b[^>]*>", html):
        classes = re.search(r'\bclass="([^"]*)"', m.group(0))
        if classes and cls in classes.group(1).split():
            return m
    return None


def has_element(html: str, tag: str, cls: str) -> bool:
    return start_tag(html, tag, cls) is not None


def element(html: str, tag: str, cls: str) -> str:
    """From that start tag to the first ``</tag>`` after it (no nesting of
    the same tag is expected). Raises ValueError when there is none."""
    m = start_tag(html, tag, cls)
    if m is None:
        raise ValueError(f'no <{tag}> with class "{cls}"')
    return html[m.start() : html.index(f"</{tag}>", m.start())]
