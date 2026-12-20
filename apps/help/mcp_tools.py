"""The help pages as MCP resources (``smallstack://help/<section>/<slug>``).

An MCP client lists them with resources/list and reads one as Markdown with
resources/read, so a user can attach "how do approvals work?" to a
conversation, or an agent can read the site's own documentation. Pages in the
root section have no section segment: ``smallstack://help/<slug>``.

No new exposure: the same Markdown is already public at ``/llms.txt``,
``/llms-full.txt`` and each page's ``.md`` alternate, and it follows the same
gating (``get_all_sections`` hides the SmallStack docs section when it is turned
off). The module is named ``mcp_tools`` because that is what MCP autodiscovery
imports; it registers a resource provider, not tools.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from apps.mcp.server import Resource, ResourceContents, register_resource_provider

URI_PREFIX = "smallstack://help/"
MIME_TYPE = "text/markdown"


def page_uri(section: str, slug: str) -> str:
    return f"{URI_PREFIX}{section}/{slug}" if section else f"{URI_PREFIX}{slug}"


def _pages() -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    from .utils import get_all_sections

    for section in get_all_sections():
        for page in section.get("pages") or []:
            yield section, page


class HelpResourceProvider:
    """Every help page any signed-in MCP user can open (help is public)."""

    def list_resources(self, user: Any) -> Iterable[Resource]:
        out = []
        for section, page in _pages():
            title = str(page.get("title") or page["slug"])
            section_title = str(section.get("title") or "")
            out.append(
                Resource(
                    uri=page_uri(section["slug"], page["slug"]),
                    name=f"{section_title}: {title}" if section_title else title,
                    title=title,
                    description=str(page.get("description") or ""),
                    mime_type=MIME_TYPE,
                )
            )
        return out

    def read_resource(self, uri: str, user: Any) -> ResourceContents | None:
        if not uri.startswith(URI_PREFIX):
            return None
        rest = uri[len(URI_PREFIX) :]
        section, _, slug = rest.rpartition("/")
        # Only a page the listing offers: the slug never reaches a file path
        # unless it is one of the real pages, so "../" goes nowhere.
        if not any(s["slug"] == section and p["slug"] == slug for s, p in _pages()):
            return None
        from .utils import get_help_page_markdown

        page = get_help_page_markdown(slug, section)
        if page is None:
            return None
        return ResourceContents(uri=uri, text=page["markdown"], mime_type=MIME_TYPE)


def register_help_resources() -> None:
    """Register (again) — idempotent; tests call it after clearing the registry."""
    register_resource_provider("help", HelpResourceProvider())


register_help_resources()
