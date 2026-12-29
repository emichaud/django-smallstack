"""Field transform system for SmallStack CRUD views.

Transforms control how field values are rendered in table cells (inline)
and optionally provide an expanded view (modal/panel loaded via HTMX).

Built-in transforms:
    "preview"   — Truncate long text with click-to-expand modal (JSON/MD/text tabs)
    "localtime" — Timezone-aware datetime with tooltip

Usage on CRUDView:
    class TicketCRUD(CRUDView):
        field_transforms = {
            "description": "preview",
            "created_at": "localtime",
            "status": ("badge", {"colors": STATUS_COLORS}),
        }

Custom transforms register via AppConfig.ready():
    from apps.smallstack.transforms import register

    class CurrencyTransform(FieldTransform):
        name = "currency"
        def inline(self, value, obj, field_name, context, symbol="$", decimals=2):
            return f"{symbol}{float(value):,.{decimals}f}"

    register(CurrencyTransform())
"""

import html
import json
import re
from collections.abc import Sequence
from html.parser import HTMLParser
from typing import Any, TypedDict

import markdown
import yaml
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe
from markdown.extensions import Extension
from markdown.extensions.sane_lists import SaneListExtension
from markdown.inlinepatterns import (
    ImageInlineProcessor,
    ImageReferenceInlineProcessor,
    LinkInlineProcessor,
    ReferenceInlineProcessor,
    ShortImageReferenceInlineProcessor,
    ShortReferenceInlineProcessor,
)
from markdown.postprocessors import Postprocessor
from markdown.preprocessors import Preprocessor
from markdown.treeprocessors import Treeprocessor

# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------


class FieldTransform:
    """Base class for field transforms.

    Subclasses must set ``name`` and implement ``inline()``.
    Transforms with ``has_expanded = True`` also implement ``expanded()``
    and are accessible via the HTMX field-preview endpoint.
    """

    name: str = ""
    has_expanded: bool = False

    def inline(self, value: Any, obj: Any, field_name: str, context: Any, **options: Any) -> Any:
        """Render the table-cell representation.

        Receives the *cooked* value (after choice display, boolean, null handling).
        Returns str or SafeString.
        """
        return value

    def expanded(self, raw_value: Any, obj: Any, field_name: str, context: Any, **options: Any) -> dict[str, Any]:
        """Render the modal/panel content.

        Receives the *raw* attribute value (for proper JSON/markdown rendering).
        Returns a dict of template context vars.
        """
        raise NotImplementedError

    def get_expanded_template(self) -> str:
        """Template for expanded view. Override for custom layouts."""
        return "smallstack/crud/object_field_preview.html"


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_registry: dict[str, FieldTransform] = {}


def register(transform: FieldTransform) -> None:
    """Register a transform instance by its name."""
    _registry[transform.name] = transform


def get(name: str) -> FieldTransform | None:
    """Look up a registered transform. Returns None if not found."""
    return _registry.get(name)


# ---------------------------------------------------------------------------
# Format detection and rendering helpers (moved from crud.py)
# ---------------------------------------------------------------------------


def _detect_format(text: str) -> str:
    """Detect whether text is JSON, Markdown, or plain text."""
    t = text.strip()
    if t and ((t[0] == "{" and t[-1] == "}") or (t[0] == "[" and t[-1] == "]")):
        try:
            json.loads(t)
            return "json"
        except (json.JSONDecodeError, ValueError):
            pass
    md_patterns = [
        r"^#{1,6}\s",
        r"^\s*[-*+]\s",
        r"\[.+\]\(.+\)",
        r"```[\s\S]*```",
        r"^\|.*\|$",
        r"\*\*.+\*\*",
        r"^>\s",
    ]
    for pattern in md_patterns:
        if re.search(pattern, t, re.MULTILINE):
            return "markdown"
    return "text"


def _render_json_preview(text: str) -> SafeString | str:
    """Render JSON with syntax-highlighted spans, or empty string if not valid JSON."""
    t = text.strip()
    try:
        obj = json.loads(t)
        pretty = json.dumps(obj, indent=2, ensure_ascii=False)
    except (json.JSONDecodeError, ValueError):
        return ""
    escaped = escape(pretty)
    # Apply syntax spans (same CSS classes as the old JS version)
    html = re.sub(r"(&quot;(?:\\.|[^&])*?&quot;)\s*:", r'<span class="json-key">\1</span>:', escaped)
    html = re.sub(r":\s*(&quot;(?:\\.|[^&])*?&quot;)", r': <span class="json-str">\1</span>', html)
    html = re.sub(r":\s*(true|false)", r': <span class="json-bool">\1</span>', html)
    html = re.sub(r":\s*(-?\d+\.?\d*)", r': <span class="json-num">\1</span>', html)
    html = re.sub(r":\s*(null)", r': <span class="json-null">\1</span>', html)
    return mark_safe(html)


# URL schemes allowed in rendered-markdown links/images. Anything else
# (``javascript:``, ``data:``, ``vbscript:`` …) is a stored-XSS vector.
_ALLOWED_URL_SCHEMES = {"http", "https", "mailto", "ftp", "tel"}
_URL_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.\-]*):", re.IGNORECASE)


def _is_safe_url(url: str) -> bool:
    """Whether ``url`` is safe to keep as an ``href``/``src``.

    False only when it carries a scheme outside the allowlist. The value is read
    as the browser will read it: character references are decoded (the
    serializer writes an author's ``&#106;`` or ``&colon;`` through unescaped,
    and the browser decodes it, so ``&#106;avascript:`` *is* ``javascript:``),
    repeatedly, so a reference that decodes to another is decoded too; then C0
    control characters, spaces and other whitespace are removed, as the URL
    parser strips or ignores them (``java\\tscript:``, ``\\x01javascript:``
    still fire). Evaluation 56, H5-1. Relative URLs and fragments (no scheme)
    are safe.
    """
    if not url:
        return True
    decoded = url
    for _ in range(5):  # a reference that decodes to another reference
        again = html.unescape(decoded)
        if again == decoded:
            break
        decoded = again
    cleaned = re.sub(r"[\x00-\x20\x7f\s]+", "", decoded)
    match = _URL_SCHEME_RE.match(cleaned)
    return True if not match else match.group(1).lower() in _ALLOWED_URL_SCHEMES


# Python-Markdown's inline placeholder (STX "klzzwxh:" n ETX), whole or cut.
_INLINE_PLACEHOLDER = re.compile("\x02klzzwxh:[0-9]+\x03?|[\x02\x03]")


class _SafeUrlTreeprocessor(Treeprocessor):
    """Blank ``href``/``src`` values that use a disallowed URL scheme.

    Also blanks one that swallowed an inline placeholder: an image or link
    whose destination runs on over the next lines (``![i](x" …`` with an
    unclosed quote) takes in the placeholders of the links after it, which
    Python-Markdown never restores inside an attribute, so ``klzzwxh:000``
    showed in the page (main-review T3-9). Such a URL is text, not a
    destination; any other attribute just loses the placeholder.
    """

    def run(self, root):
        for el in root.iter():
            for name, value in list(el.attrib.items()):
                if "\x02" in value or "\x03" in value:
                    blank = {"href": "#", "src": ""}.get(name)
                    el.set(name, _INLINE_PLACEHOLDER.sub("", value) if blank is None else blank)
                    if el.tail and el.tail.startswith("\x03"):
                        el.tail = el.tail[1:]  # the cut placeholder's end
            if el.tag == "a" and "href" in el.attrib and not _is_safe_url(el.attrib["href"]):
                el.set("href", "#")
            elif el.tag == "img" and "src" in el.attrib and not _is_safe_url(el.attrib["src"]):
                el.set("src", "")
        return root


def harden_markdown_renderer(renderer: "markdown.Markdown") -> "markdown.Markdown":
    """Neutralize the two stored-XSS vectors on a ``markdown.Markdown`` instance,
    in place, before ``.convert()``. Use on **any** renderer that processes
    untrusted (user- or AI-authored) content:

    1. **Raw HTML** — deregister the ``html_block`` preprocessor + ``html`` inline
       pattern, so raw ``<script>`` / ``<img onerror>`` render as escaped *text*.
       (Python-Markdown removed ``safe_mode``; this is the version-independent
       equivalent, and unlike pre-escaping it keeps fenced code single-escaped.)
    2. **Dangerous URL schemes** — a tree processor blanks ``href``/``src`` values
       using ``javascript:`` / ``data:`` / ``vbscript:`` etc.

    Extensions are the caller's responsibility: do NOT enable ``md_in_html`` (raw
    HTML) or ``attr_list`` (attribute/event-handler injection) for untrusted input.
    """
    renderer.preprocessors.deregister("html_block", strict=False)
    renderer.inlinePatterns.deregister("html", strict=False)
    renderer.treeprocessors.register(_SafeUrlTreeprocessor(renderer), "safe_urls", 5)
    return renderer


class RenderedMarkdown(TypedDict):
    """Output of :func:`render_markdown`."""

    html: str
    toc: str
    toc_tokens: list[dict]


# A list item's marker: a bullet, or the number 1 (only "1." / "1)" may start
# a list in the middle of a paragraph, as in CommonMark, so a wrapped line that
# happens to begin "2026. was…" stays prose). Up to three spaces of indent:
# four is an indented code block.
_LIST_START = re.compile(r"^ {0,3}(?:[-*+]|1[.)])[ \t]+\S")
# Any item, at any indent (a nested one is judged against its parent's).
_LIST_ITEM = re.compile(r"^ *(?:[-*+]|\d{1,9}[.)]) +\S")
# A code fence opening inside a list item (``fenced_code`` takes only the ones
# at column 0): its indent and its fence.
_FENCE_OPEN = re.compile(r"^( *)(`{3,}|~{3,})")


class _ListAfterParagraphPreprocessor(Preprocessor):
    """Lists as GitHub, CommonMark and every chat model write them.

    1. **A list right after a paragraph.** Python-Markdown needs a blank line
       first: ``"Next come:\\n- A\\n- B"`` was one paragraph with the dashes in
       it. The blank line is inserted. Only a bullet or ``1.`` starts a list
       mid-paragraph (CommonMark's rule), so a wrapped line that begins
       ``2026. was…`` stays prose.
    2. **A nested list indented to its parent's text** (2 spaces under ``- ``,
       3 under ``1. ``). Python-Markdown nests only at 4 spaces a level, so
       such a list came out flattened into its parent's siblings, or (with
       ``sane_lists``, a bullet list under a numbered item) as literal dashes.
       An item line, or a line inside one, indented less than its level needs
       is re-indented to 4 spaces a level; anything already deep enough is
       left exactly as written.
    3. **A bulleted list straight after a numbered one** (or the reverse), no
       blank line between: two lists, as in CommonMark. ``sane_lists`` alone
       made the second list text inside the first one's last item; the blank
       line is inserted.
    4. **A code fence inside an item**, indented to the item's text.
       ``fenced_code`` only takes fences at column 0, so it was never code,
       and re-indenting its lines turned a ``# comment`` in it into a
       heading. The fence is handed to ``fenced_code`` here, dedented, and
       its code placeholder put in the item.

    Runs after ``normalize_whitespace`` (tabs are spaces by then) and after
    ``fenced_code`` / ``html_block`` have set code and raw HTML aside (they're
    single placeholder lines). A line outside a list is never re-indented, so
    an indented code block stays one.
    """

    def run(self, lines: list[str]) -> list[str]:
        out: list[str] = []
        # The open items: (marker indent and text column, in the input's
        # columns; where the item starts in ``out``; numbered or not).
        stack: list[tuple[int, int, int, bool]] = []
        prev_blank = True
        prev_para = False  # the last line was paragraph text, not an item's own line
        i = 0
        while i < len(lines):
            line = lines[i]
            i += 1
            if not line.strip():
                prev_blank = True
                prev_para = False
                out.append(line)
                continue
            indent = len(line) - len(line.lstrip(" "))
            fence = _FENCE_OPEN.match(line) if stack else None
            if fence:
                while stack and indent < stack[-1][1]:
                    stack.pop()  # a fence left of an item's text ends it
                code = None
                if stack and indent < stack[-1][1] + 4:  # 4 past the text: an indented code block
                    code = self._fence(lines, i - 1, indent, fence.group(2))
                if code is not None:
                    taken, code_lines = code
                    i += taken - 1
                    # In a loose item (a blank line in it, or right after the
                    # fence) the code is a block of its own, not inside a <p>;
                    # in a tight one it follows the item's text.
                    loose = "" in out[stack[-1][2] :] or (i < len(lines) and not lines[i].strip())
                    if loose and not prev_blank:
                        out.append("")
                    out.extend(" " * (4 * len(stack)) + c for c in code_lines)
                    if loose:
                        out.append("")
                    prev_blank = loose
                    continue
            item = _LIST_ITEM.match(line)
            if stack and not prev_blank and not item:
                out.append(line)  # a continuation of the text above: as written
                prev_blank = False
                continue
            in_list = bool(stack)
            # Close the items this line isn't inside: it starts left of their
            # text (a sibling starts at its marker, so the last one closes).
            closed: list[tuple[int, int, int, bool]] = []
            while stack and indent < stack[-1][1]:
                closed.append(stack.pop())
            if item and stack and indent >= stack[-1][1] + 4:
                item = None  # deep enough to be a code block inside the item
            if item and not in_list and (indent > 3 or not (prev_blank or _LIST_START.match(line))):
                item = None  # an indented code block, or prose that starts "2."
            if item:
                numbered = item.group(0).lstrip(" ")[0].isdigit()
                # Stepping back out of a nested list in a loose list (a blank
                # line since its sibling began): Python-Markdown reads blank-
                # separated blocks, and the nested list's block would take
                # this item in too.
                leaves_loose = len(closed) > 1 and "" in out[closed[-1][2] :]
                # The previous sibling is the other kind: a new list.
                switches = bool(closed) and closed[-1][3] != numbered
                if not prev_blank and (prev_para or not in_list or leaves_loose or switches):
                    # A list right after a paragraph (a heading, a table…), or
                    # a nested one after a paragraph inside an item.
                    out.append("")
                # item.end() - 1: where its text starts
                stack.append((indent, item.end() - 1, len(out), numbered))
                out.append(self._indent(line, indent, stack[:-1]))
            elif stack:
                out.append(self._indent(line, indent, stack))
            else:
                out.append(line)
            prev_para = not item
            prev_blank = False
        return out

    def _fence(self, lines: list[str], start: int, indent: int, fence: str) -> tuple[int, list[str]] | None:
        """The fence opening at ``lines[start]`` as ``fenced_code`` renders it:
        (how many lines it takes, its placeholder lines). None when it isn't
        closed or ``fenced_code`` isn't on (left as written then)."""
        if "fenced_code_block" not in self.md.preprocessors:
            return None
        fenced_code = self.md.preprocessors["fenced_code_block"]
        for end in range(start + 1, len(lines)):
            if lines[end].strip() == fence:
                break
        else:
            return None
        # Each line loses up to the fence's own indent, as in CommonMark.
        block = [ln[min(indent, len(ln) - len(ln.lstrip(" "))) :] for ln in lines[start : end + 1]]
        rendered = [ln for ln in fenced_code.run(block) if ln.strip()]  # the placeholder
        if len(rendered) != 1:  # not a fence fenced_code takes (an odd info string): as written
            return None
        return end - start + 1, rendered

    @staticmethod
    def _indent(line: str, indent: int, stack: list[tuple[int, int, int, bool]]) -> str:
        """*line* at the 4-spaces-a-level indent its depth needs, keeping any
        indent past its parent's text (code inside an item stays code); as
        written when it's already deep enough."""
        level = len(stack)
        if level == 0 or indent >= 4 * level:
            return line
        return " " * (4 * level + max(0, indent - stack[-1][1])) + line.lstrip(" ")


class ListsExtension(Extension):
    """Lists the way people write them: ``sane_lists`` (a bulleted list and a
    numbered one after it stay two lists) plus a list allowed straight after a
    paragraph (:class:`_ListAfterParagraphPreprocessor`). Both renderers use
    it: :func:`render_markdown` and the help pages'."""

    def extendMarkdown(self, md: "markdown.Markdown") -> None:
        md.registerExtension(self)
        SaneListExtension().extendMarkdown(md)
        # Below fenced_code (25) and html_block (20): code and raw HTML are
        # already set aside when this reads the lines.
        md.preprocessors.register(_ListAfterParagraphPreprocessor(md), "list_after_paragraph", 15)


def _bracket_ends(data: str) -> list[int | None]:
    """For each index of *data*, the index just past the ``]`` that closes a
    ``[`` opened before it, or ``None`` when none does: what Python-Markdown's
    ``LinkInlineProcessor._findBracketEnds`` (3.11) computes. ``ends[i]``
    depends only on ``data[i:]``, which is what :class:`_LinkText` relies on.

    Only the brackets are visited: the indexes from just after one bracket up
    to the next one all stand at the same depth, so they share an answer."""
    ends: list[int | None] = [None] * (len(data) + 1)
    depth = 0
    # One run per bracket: [run start, the bracket's index, its answer].
    runs: list[list[Any]] = []
    # The runs still waiting for their "]", each with the depth before it.
    stack: list[tuple[list[Any], int]] = []
    start = 0
    for match in _BRACKET.finditer(data):
        pos = match.start()
        run = [start, pos, None]
        runs.append(run)
        stack.append((run, depth))
        if data[pos] == "[":
            depth += 1
        else:
            depth -= 1
            while stack and depth < stack[-1][1]:
                stack.pop()[0][2] = pos + 1
        start = pos + 1
    for first, last, end in runs:
        if end is not None:
            ends[first : last + 1] = [end] * (last + 1 - first)
    return ends


_BRACKET = re.compile(r"[\[\]]")


class _LinkText:
    """``getText`` for Python-Markdown's link and image processors that
    doesn't read the whole paragraph again for every link (evaluation 56, H4-4).

    Python-Markdown 3.11 finds the closing ``]`` for every index of the text
    at once and keeps that table while the text is the same object. But the
    text is rebuilt after every link it turns into a placeholder, so a
    paragraph of *n* links rebuilt the table *n* times: 5,000 images in one
    paragraph took 68–91 s. The answer for an index depends only on the text
    from it to the end, and a match only replaces text *before* the next
    index, so the table built once still answers for the rebuilt text,
    shifted by the change in length: this checks the tail is the same (a
    C-speed compare) and builds a new table only when it isn't.
    """

    def __init__(self) -> None:
        self._data: str | None = None
        self._ends: list[int | None] = []

    def __call__(self, data: str, index: int) -> tuple[str, int, bool]:
        old = self._data
        shift = 0
        if old is not data:
            shift = len(old) - len(data) if old is not None else 0
            if old is None or index + shift < 0 or not old.endswith(data[index:]):
                self._data, self._ends, shift = data, _bracket_ends(data), 0
        end = self._ends[index + shift]
        if end is None:
            # Python-Markdown returns the rest of the text here, a copy per
            # unclosed "[" that every caller below drops unread.
            return "", len(data), False
        end -= shift
        return data[index : end - 1], end, True


#: Python-Markdown's own link and image processors. Each one's
#: ``handleMatch`` reads ``getText``'s text only when it is handled, which
#: :class:`_LinkText` relies on; a subclass from another extension keeps its
#: own ``getText``.
_LINK_PROCESSORS = (
    LinkInlineProcessor,
    ImageInlineProcessor,
    ReferenceInlineProcessor,
    ShortReferenceInlineProcessor,
    ImageReferenceInlineProcessor,
    ShortImageReferenceInlineProcessor,
)


class LinearLinksExtension(Extension):
    """Give each of Python-Markdown's link and image processors (inline,
    reference and short forms) a :class:`_LinkText`, so finding the end of a
    link's text no longer reads the whole paragraph again for every link
    (evaluation 56, H4-4). Output is unchanged. Both renderers use it:
    :func:`render_markdown` and the help pages'."""

    def extendMarkdown(self, md: "markdown.Markdown") -> None:
        md.registerExtension(self)
        for processor in md.inlinePatterns:
            if type(processor) in _LINK_PROCESSORS:
                processor.getText = _LinkText()  # type: ignore[method-assign]


#: The class on a rendered link that holds only images and no text. theme.css
#: keeps the prose-link hover underline off such a link (a picture doesn't take
#: an underline), and only off it: a link with text and an image still
#: underlines (evaluation 56 G6-3; CSS's ``:only-child`` ignores text nodes).
MEDIA_LINK_CLASS = "media-link"


class _MediaLinkTreeprocessor(Treeprocessor):
    """Add :data:`MEDIA_LINK_CLASS` to each ``<a>`` whose content is images only."""

    def run(self, root):
        for el in root.iter("a"):
            children = list(el)
            if not children or (el.text or "").strip():
                continue
            if all(child.tag in ("img", "svg") and not (child.tail or "").strip() for child in children):
                classes = (el.get("class") or "").split()
                if MEDIA_LINK_CLASS not in classes:
                    el.set("class", " ".join([*classes, MEDIA_LINK_CLASS]))
        return root


#: Elements an image-only link may hold (with what's inside them): pictures,
#: not text.
_MEDIA_ELEMENTS = frozenset({"img", "svg", "picture"})


def _start_tag(tag: str, attrs: list[tuple[str, str | None]]) -> str:
    parts = [tag]
    for name, value in attrs:
        parts.append(name if value is None else f'{name}="{escape(value)}"')
    return "<" + " ".join(parts) + ">"


class _MediaLinkFinder(HTMLParser):
    """Find each ``<a>`` whose content is only ``<img>``, ``<svg>`` and
    ``<picture>`` elements and space, with the HTML parser: attribute values
    with ``<`` or ``>`` in them, ``data-class`` beside ``class``, and pictures
    are read as a browser reads them (evaluation 56 H3-2)."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        # getpos() counts lines by "\n", as this does.
        self._line_starts = [0, *(m.end() for m in re.finditer("\n", text))]
        #: ``(start, end, rebuilt start tag)`` of each link to mark.
        self.edits: list[tuple[int, int, str]] = []
        self._link: dict[str, Any] | None = None

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        link = self._link
        if tag == "a":
            # A link inside a link isn't valid HTML: neither is marked.
            if link is not None:
                link["media"] = False
                self._link = None
                return
            raw = self.get_starttag_text() or ""
            start = self._offset()
            self._link = {
                "start": start,
                "end": start + len(raw),
                "attrs": attrs,
                "media": True,
                "seen": False,
                "inside": None,
                "depth": 0,
            }
            return
        if link is None:
            return
        if link["inside"] is not None:  # within an <svg> or <picture>: anything goes
            if tag == link["inside"]:
                link["depth"] += 1
            return
        if tag in _MEDIA_ELEMENTS:
            link["seen"] = True
            if tag != "img":  # img is void; svg and picture wait for their end tag
                link["inside"], link["depth"] = tag, 1
        else:
            link["media"] = False

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        link = self._link
        if link is None or link["inside"] is not None or tag == "a":
            return
        if tag in _MEDIA_ELEMENTS:
            link["seen"] = True
        else:
            link["media"] = False

    def handle_endtag(self, tag: str) -> None:
        link = self._link
        if link is None:
            return
        if link["inside"] is not None:
            if tag == link["inside"]:
                link["depth"] -= 1
                if link["depth"] == 0:
                    link["inside"] = None
            return
        if tag != "a":
            return
        self._link = None
        if link["media"] and link["seen"]:
            self._mark(link)

    def handle_data(self, data: str) -> None:
        link = self._link
        if link is not None and link["inside"] is None and data.strip():
            link["media"] = False

    def _mark(self, link: dict[str, Any]) -> None:
        attrs = list(link["attrs"])
        for at, (name, value) in enumerate(attrs):
            if name == "class":
                classes = (value or "").split()
                if MEDIA_LINK_CLASS in classes:
                    return
                attrs[at] = (name, " ".join([*classes, MEDIA_LINK_CLASS]))
                break
        else:
            attrs.append(("class", MEDIA_LINK_CLASS))
        self.edits.append((link["start"], link["end"], _start_tag("a", attrs)))


def mark_raw_media_links(html: str) -> str:
    """*html* with :data:`MEDIA_LINK_CLASS` added to each image-only ``<a>``
    (:class:`_MediaLinkFinder`); only those start tags are rewritten, the rest
    of the text is kept as it was."""
    if "<a" not in html and "<A" not in html:
        return html
    finder = _MediaLinkFinder(html)
    finder.feed(html)
    finder.close()
    for start, end, tag in reversed(finder.edits):
        html = html[:start] + tag + html[end:]
    return html


class _RawMediaLinkPostprocessor(Postprocessor):
    """Mark image-only links written as raw HTML (``<a href><img></a>`` in a
    help page). They never reach the tree, so :class:`_MediaLinkTreeprocessor`
    can't see them (evaluation 56 H2-5). The hardened renderer escapes raw
    HTML, so there this finds nothing to mark."""

    def run(self, text: str) -> str:
        return mark_raw_media_links(text)


class MediaLinksExtension(Extension):
    """Mark image-only links (:class:`_MediaLinkTreeprocessor`, and
    :class:`_RawMediaLinkPostprocessor` for raw HTML). Both renderers use it:
    :func:`render_markdown` and the help pages'."""

    def extendMarkdown(self, md: "markdown.Markdown") -> None:
        md.registerExtension(self)
        # After "inline" (20), which builds the links and images.
        md.treeprocessors.register(_MediaLinkTreeprocessor(md), "media_links", 4)
        # After "raw_html" (30), which puts the stashed raw HTML back.
        md.postprocessors.register(_RawMediaLinkPostprocessor(md), "raw_media_links", 25)


# Structural, output-only extensions — safe for untrusted input.
_DEFAULT_MD_EXTENSIONS: tuple[str, ...] = ("fenced_code", "tables")

# Extensions that reopen a stored-XSS vector `harden_markdown_renderer` closes,
# and which it cannot defend against: `attr_list` / `legacy_attrs` let authored
# markdown set arbitrary attributes (including `onclick=`), and `md_in_html`
# restores raw-HTML passthrough. Rejected outright rather than documented,
# because the `extensions` override is otherwise an invitation to enable one.
_UNSAFE_MD_EXTENSIONS: frozenset[str] = frozenset({"attr_list", "legacy_attrs", "md_in_html"})

_TABLE_OPEN = re.compile(r"<table\b[^>]*>")


def wrap_tables(html: str) -> str:
    """Put each ``<table>`` in a ``<div class="md-table">`` that scrolls sideways.

    A markdown table is as wide as its widest unbreakable cell (a setting name
    in ``code``, a long URL), and a reading column is 600–800px: with nothing to
    scroll it, a wide table ran under the help page's "On this page" sidebar
    and out of a runbook's card. The wrapper is the scroller (``.md-table`` in
    ``components.css``, which every themed page and the public blog load); the
    table keeps its own width and styling. Applied to rendered output only, so
    a ``<table>`` typed into untrusted markdown, already escaped to text by
    :func:`harden_markdown_renderer`, is not matched.
    """
    if "<table" not in html:
        return html
    return _TABLE_OPEN.sub(lambda m: '<div class="md-table">' + m.group(0), html).replace("</table>", "</table></div>")


def render_markdown(
    content: str,
    *,
    extensions: Sequence[str] | None = None,
    toc: bool = True,
) -> RenderedMarkdown:
    """Render untrusted markdown to safe HTML, with TOC metadata.

    **The** renderer for user- and AI-authored markdown anywhere in SmallStack
    (runbook documents, blog posts, CRUD field previews). Its output is emitted
    with ``|safe``, so :func:`harden_markdown_renderer` is applied
    unconditionally: raw HTML renders as escaped *text* and dangerous URL
    schemes are blanked.

    ``extensions`` defaults to ``fenced_code`` + ``tables``. ``toc=True``
    additionally enables the ``toc`` extension with permalinks off and
    populates the ``toc`` / ``toc_tokens`` keys (ids are still emitted, so
    deep links work).

    The ``extensions`` override exists so a fork can opt into something richer
    (``codehilite``, say) and own that decision. It cannot be used to weaken
    the sanitizer: ``attr_list``, ``legacy_attrs`` and ``md_in_html`` raise
    :class:`ValueError`, because those three reopen stored-XSS vectors that
    :func:`harden_markdown_renderer` closes and *cannot* defend against —
    hardening strips raw HTML and bad URL schemes, not authored attributes.

    Raises eagerly rather than dropping them silently: a caller asking for
    ``attr_list`` should learn why it is refused, not wonder why the syntax
    does nothing. The extension list is a code constant, so this can only fire
    on a programming error, never on user input.

    Note ``apps/help/utils.py`` has its own *unhardened* renderer for bundled,
    developer-authored docs — it enables exactly these extensions on trusted
    content. Do not reach for that one on user content.
    """
    exts = list(_DEFAULT_MD_EXTENSIONS if extensions is None else extensions)
    unsafe = sorted(_UNSAFE_MD_EXTENSIONS.intersection(e for e in exts if isinstance(e, str)))
    if unsafe:
        raise ValueError(
            f"render_markdown() refuses the stored-XSS extension(s) {unsafe}: this renderer "
            "handles untrusted, user- and AI-authored markdown. If you need them for trusted "
            "developer-authored content, build your own markdown.Markdown instance."
        )
    configs: dict[str, dict[str, Any]] = {}
    if toc:
        if "toc" not in exts:
            exts.append("toc")
        configs["toc"] = {"permalink": False}

    renderer = markdown.Markdown(
        extensions=[*exts, ListsExtension(), MediaLinksExtension(), LinearLinksExtension()], extension_configs=configs
    )
    harden_markdown_renderer(renderer)
    html = wrap_tables(renderer.convert(content))
    return {
        "html": html,
        "toc": getattr(renderer, "toc", ""),
        "toc_tokens": getattr(renderer, "toc_tokens", []),
    }


def _render_markdown_preview(text: str) -> SafeString:
    """Render untrusted markdown to safe HTML for the field-preview modal."""
    return mark_safe(render_markdown(text, toc=False)["html"])


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------

_FM_KEYVAL = re.compile(r"[\w.\-]+\s*:\s*.*")
_FM_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def split_frontmatter(text: str) -> tuple[str, str]:
    """Split markdown into ``(raw_frontmatter, body)``.

    ``raw_frontmatter`` is the YAML *inside* the ``---`` fences (``""`` when
    there is none); ``body`` is everything else, stripped.

    Robust to:
      * CRLF / LF line endings and a leading BOM,
      * blank lines or a standalone image before the block — an image inserted
        at the top of a document is a common way frontmatter gets pushed below
        the first line (and then renders as body text). Anything skipped this
        way is kept in ``body``.

    Only a ``---`` fenced block whose every line is ``key: value`` counts as
    frontmatter, so genuine ``---`` thematic breaks with prose between them are
    left alone. That check is why this is not ``text.split("---", 2)``.
    """
    if text.startswith("\ufeff"):
        text = text[1:]

    lines = text.splitlines(keepends=True)
    i = 0
    # Skip leading blank lines and standalone images (kept in the body).
    while i < len(lines) and (not lines[i].strip() or _FM_IMAGE.fullmatch(lines[i].strip())):
        i += 1

    if i < len(lines) and lines[i].strip() == "---":
        j = i + 1
        while j < len(lines) and lines[j].strip() != "---":
            j += 1
        if j < len(lines):  # found the closing fence
            block = [ln.strip() for ln in lines[i + 1 : j] if ln.strip()]
            if block and all(_FM_KEYVAL.fullmatch(ln) for ln in block):
                body = "".join(lines[:i] + lines[j + 1 :]).strip()
                return "".join(lines[i + 1 : j]), body

    return "", text.strip()


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse leading YAML frontmatter, returning ``(metadata, body)``.

    ``metadata`` is ``{}`` when there is no frontmatter or the block does not
    parse as a YAML mapping — malformed frontmatter must never cost us the
    document body, so parse errors degrade to "no metadata" rather than raising.
    """
    raw, body = split_frontmatter(text)
    if not raw:
        return {}, body
    try:
        loaded = yaml.safe_load(raw)
    except yaml.YAMLError:
        return {}, body
    return (loaded, body) if isinstance(loaded, dict) else ({}, body)


# ---------------------------------------------------------------------------
# Built-in: PreviewTransform
# ---------------------------------------------------------------------------

TRUNCATE_THRESHOLD = 50


class PreviewTransform(FieldTransform):
    """Truncate long text in list view, with click-to-expand HTMX modal.

    Options:
        threshold (int): Character threshold for truncation (default 50).
    """

    name = "preview"
    has_expanded = True

    def inline(
        self,
        value: Any,
        obj: Any,
        field_name: str,
        context: Any,
        threshold: int | None = None,
        **options: Any,
    ) -> Any:
        from django.utils.safestring import SafeString

        # Link fields should not be truncated — they render as clickable links
        if options.get("is_link_field"):
            return value

        threshold = threshold or TRUNCATE_THRESHOLD

        # Only truncate plain strings, not already-safe HTML
        if not isinstance(value, str) or isinstance(value, SafeString):
            return value
        if len(value) <= threshold:
            return value

        truncated = value[:threshold].rstrip()

        # Read url_base from template context (works with real Context or dict)
        url_base = ""
        if context:
            try:
                url_base = context["url_base"]
            except (KeyError, TypeError):
                url_base = context.get("url_base", "") if isinstance(context, dict) else ""

        if url_base and hasattr(obj, "pk"):
            preview_url = reverse(
                f"{url_base}-field-preview",
                kwargs={"pk": obj.pk, "field_name": field_name},
            )
            return mark_safe(
                f'<span class="field-preview-trigger" '
                f'hx-get="{preview_url}" '
                f'hx-target="#field-preview-content" '
                f'hx-swap="innerHTML">'
                f"{escape(truncated)}"
                f'<span class="field-preview-more" title="Click to preview full content">&hellip;</span>'
                f"</span>"
            )
        return mark_safe(
            f'<span class="field-preview-trigger">'
            f"{escape(truncated)}"
            f'<span class="field-preview-more" title="Click to preview full content">&hellip;</span>'
            f"</span>"
        )

    def expanded(self, raw_value: Any, obj: Any, field_name: str, context: Any, **options: Any) -> dict[str, Any]:
        if isinstance(raw_value, (dict, list)):
            raw_text = json.dumps(raw_value, ensure_ascii=False)
        else:
            raw_text = str(raw_value) if raw_value is not None else ""

        fmt = _detect_format(raw_text)
        return {
            "raw_text": raw_text,
            "detected_format": fmt,
            "json_html": _render_json_preview(raw_text),
            "markdown_html": _render_markdown_preview(raw_text),
        }


# ---------------------------------------------------------------------------
# Built-in: LocaltimeTransform
# ---------------------------------------------------------------------------


class LocaltimeTransform(FieldTransform):
    """Wrap datetime values with localtime_tooltip for timezone-aware display.

    Options:
        fmt (str): Date format string (default "M d, Y g:i A T").
    """

    name = "localtime"
    has_expanded = False

    def inline(
        self,
        value: Any,
        obj: Any,
        field_name: str,
        context: Any,
        fmt: str = "M d, Y g:i A T",
        **options: Any,
    ) -> Any:
        import datetime

        if not isinstance(value, datetime.datetime):
            return value
        if context is None:
            return value

        from .templatetags.theme_tags import localtime_tooltip

        return mark_safe(localtime_tooltip(context, value, fmt=fmt, force_tooltip=True))


# ---------------------------------------------------------------------------
# Auto-register built-ins
# ---------------------------------------------------------------------------

register(PreviewTransform())
register(LocaltimeTransform())
