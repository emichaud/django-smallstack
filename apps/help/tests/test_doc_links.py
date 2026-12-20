"""The bundled docs link to help pages at their real address.

Help lives under ``/smallstack/help/``; ``/help/`` alone only redirects to its
index, so ``/help/<page>/`` is a 404. Reads the markdown rather than crawling,
so it holds whatever a project does with its own routes and help settings.
"""

from __future__ import annotations

import re
from pathlib import Path

_APPS = Path(__file__).resolve().parents[2]
_OLD_LINK = re.compile(r"""(?:\]\(|href=["'])/help/""")


def test_bundled_docs_have_no_old_prefix_help_links() -> None:
    docs = [p for pattern in ("*/docs/**/*.md", "*/content/**/*.md") for p in _APPS.glob(pattern)]
    assert docs, "no bundled docs found"
    offenders = [
        f"{path.relative_to(_APPS)}:{number}: {line.strip()[:100]}"
        for path in docs
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if _OLD_LINK.search(line)
    ]
    assert not offenders, "Use /smallstack/help/...:\n" + "\n".join(offenders)


# --- Every link a rendered help page carries resolves (main-review PX-12) ---
#
# The bundled docs are written for GitHub, so they link to each other as
# repo-relative ``.md`` files (``[MCP](mcp.md)``, ``../../../docs/skills/x.md``).
# Served under ``/smallstack/help/<section>/<slug>/`` those resolved to 404s.
# This renders every bundled page through the real view and follows each
# same-site link it carries.

_HREF = re.compile(r"""<a\s[^>]*?href=["']([^"']+)["']""")


def _help_page_urls() -> list[str]:
    from apps.help.utils import _resolve_help_url, get_all_sections

    urls = []
    for section in get_all_sections():
        for page in section["pages"]:
            url = _resolve_help_url(page["slug"], page.get("section", ""))
            if url:
                urls.append(url)
    return urls


def _internal_targets(page_url: str, html: str) -> set[str]:
    from html import unescape
    from urllib.parse import urldefrag, urljoin, urlsplit

    targets = set()
    for raw in _HREF.findall(html):
        href = unescape(raw)
        if urlsplit(href).scheme or href.startswith(("//", "#")):
            continue
        target = urldefrag(urljoin(page_url, href)).url
        if target:
            targets.add(target)
    return targets


def test_rendered_help_pages_link_to_no_missing_page(client, django_user_model, settings) -> None:
    settings.SMALLSTACK_DOCS_ENABLED = True
    client.force_login(django_user_model.objects.create_superuser("px12", "px12@example.com", "x"))
    broken = broken_help_links(client)
    assert not broken, f"{len(broken)} broken help links:\n" + "\n".join(broken)


def broken_help_links(client) -> list[str]:
    """Every rendered help page's same-site links that 404, as ``page -> target``
    (``client`` signed in as a superuser, the docs switched on)."""
    import pytest
    from django.contrib.staticfiles import finders

    pages = _help_page_urls()
    assert len(pages) > 40, pages
    seen: dict[str, int] = dict.fromkeys(pages, 200)  # each asserted below
    broken = []
    for page_url in pages:
        response = client.get(page_url, SERVER_NAME="localhost")
        assert response.status_code == 200, page_url
        # Only the article: the shell's own links are tested elsewhere.
        html = response.content.decode()
        for target in sorted(_internal_targets(page_url, html)):
            if target.startswith("/static/"):
                if not finders.find(target.removeprefix("/static/")):
                    broken.append(f"{page_url} -> {target} (no static file)")
                continue
            if target not in seen:
                seen[target] = client.get(target, SERVER_NAME="localhost").status_code
            if seen[target] == 404:
                broken.append(f"{page_url} -> {target}")
    if not seen:
        pytest.fail("no internal links followed")
    return broken


def test_doc_links_go_to_help_page_source_url_or_text(settings) -> None:
    from apps.help.utils import CONTENT_DIR, _get_app_help_sources, rewrite_doc_links

    settings.SMALLSTACK_DOCS_ENABLED = True
    source = _get_app_help_sources()["smallstack"]["dir"] / "mcp.md"
    html = (
        '<p><a href="mcp-admin.md#tokens">admin</a> '
        '<a href="../../../docs/skills/search.md">skill</a> '
        '<a href="no-such-page.md">gone</a> '
        '<a href="https://example.com/x.md">abs</a></p>'
    )
    settings.SMALLSTACK_DOCS_SOURCE_URL = "https://git.example/repo/blob/main/"
    out = rewrite_doc_links(html, source)
    assert '<a href="/smallstack/help/smallstack/mcp-admin/#tokens">admin</a>' in out
    assert '<a href="https://git.example/repo/blob/main/docs/skills/search.md">skill</a>' in out
    assert " gone " in out and "no-such-page" not in out
    assert '<a href="https://example.com/x.md">abs</a>' in out

    settings.SMALLSTACK_DOCS_SOURCE_URL = ""
    out = rewrite_doc_links(html, source)
    assert " skill " in out and "search.md" not in out
    assert CONTENT_DIR.is_dir()
