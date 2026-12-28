"""
Markdown processing utilities for the help system.

Supports hierarchical documentation with sections (folders).
Loads from multiple sources:
  - content/ - User's project documentation (conflict-free)
  - Per-app docs - Apps with help_content_dir attribute contribute docs
"""

import html
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import markdown
import yaml
from django.apps import apps
from django.conf import settings

from apps.smallstack.transforms import LinearLinksExtension, ListsExtension, MediaLinksExtension, wrap_tables

logger = logging.getLogger(__name__)

CONTENT_DIR = Path(__file__).parent / "content"
SLIDES_DIR = Path(__file__).parent / "content" / "slides"
SMALLSTACK_SECTION_SLUG = "smallstack"


def _get_app_help_sources() -> dict[str, dict]:
    """Discover help content directories from installed apps.

    Returns a dict mapping section slug to {"dir": Path, "title": str, "app_label": str}.
    Apps opt in by setting help_content_dir and help_section_slug on their AppConfig.
    """
    sources = {}
    for app_config in apps.get_app_configs():
        content_dir = getattr(app_config, "help_content_dir", None)
        section_slug = getattr(app_config, "help_section_slug", None)
        if content_dir and section_slug:
            docs_path = Path(app_config.path) / content_dir
            if docs_path.is_dir():
                sources[section_slug] = {
                    "dir": docs_path,
                    "title": getattr(app_config, "help_section_title", section_slug.replace("-", " ").title()),
                    "app_label": app_config.label,
                }
    return sources


def _get_section_dir(section: str) -> Path | None:
    """Resolve the directory for a section, checking app sources then content/."""
    if not section:
        return CONTENT_DIR

    # Check app-contributed docs
    app_sources = _get_app_help_sources()
    if section in app_sources:
        return app_sources[section]["dir"]

    # Fall back to content/ subdirectory
    content_path = CONTENT_DIR / section
    if content_path.is_dir():
        return content_path

    return None


def is_smallstack_docs_enabled() -> bool:
    """Check if SmallStack docs should be shown."""
    return getattr(settings, "SMALLSTACK_DOCS_ENABLED", True)


def get_smallstack_config() -> dict:
    """Load SmallStack docs configuration from bundled docs."""
    if not is_smallstack_docs_enabled():
        return {}

    section_dir = _get_section_dir(SMALLSTACK_SECTION_SLUG)
    if section_dir is None:
        return {}

    config_path = section_dir / "_config.yaml"
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def get_config() -> dict:
    """Load and return the help configuration (user docs only)."""
    config_path = CONTENT_DIR / "_config.yaml"
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
            # Filter out any smallstack section reference (cleanup for old configs)
            if "sections" in config:
                config["sections"] = [s for s in config["sections"] if s.get("slug") != SMALLSTACK_SECTION_SLUG]
            return config
    return {"sections": [], "variables": {}}


def get_section_config(section: str) -> dict:
    """Load configuration for a specific section."""
    if not section:
        return get_config()

    # SmallStack section
    if section == SMALLSTACK_SECTION_SLUG:
        if is_smallstack_docs_enabled():
            return get_smallstack_config()
        return {"pages": [], "variables": {}}

    # Check app sources and content/ subdirectories
    section_dir = _get_section_dir(section)
    if section_dir is not None:
        config_path = section_dir / "_config.yaml"
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
    return {"pages": [], "variables": {}}


def get_variables(section: str = "") -> dict:
    """Get merged variables from root and section configs."""
    root_config = get_config()
    variables = root_config.get("variables", {}).copy()

    if section:
        section_config = get_section_config(section)
        variables.update(section_config.get("variables", {}))

    return variables


def substitute_variables(content: str, section: str = "", extra_vars: dict | None = None) -> str:
    """
    Replace {{ variable }} placeholders with values from config.

    Uses a simple regex-based substitution that's safer than running
    content through Django's template engine.
    """
    variables = get_variables(section)
    if extra_vars:
        variables.update(extra_vars)

    def replace_var(match):
        var_name = match.group(1).strip()
        return str(variables.get(var_name, match.group(0)))

    return re.sub(r"\{\{\s*(\w+)\s*\}\}", replace_var, content)


def render_markdown(content: str, anchors: bool = True) -> dict:
    """
    Render markdown content to HTML with table of contents.

    ``anchors=False`` leaves out the table of contents and the heading ids and
    permalinks that go with it — for a page shown inside another page (a help
    bubble's modal), where those ids could clash with the host page's own.

    Returns a dict with:
        - html: The rendered HTML content
        - toc: HTML table of contents
        - toc_tokens: Structured TOC data

    SECURITY / trust boundary: this renders **trusted, bundled** markdown
    (dev-authored files under content/ and each app's docs/), so it deliberately
    enables ``attr_list`` + ``md_in_html`` for rich formatting and the output is
    rendered with ``|safe``. The output is NOT hardened. If help content ever
    becomes user- or AI-editable, this becomes a stored-XSS vector: at that point
    drop ``attr_list`` / ``md_in_html`` and apply
    ``apps.smallstack.transforms.harden_markdown_renderer`` (as the runbook
    renderer does for its untrusted documents).
    """
    extensions = ["fenced_code", "tables", "attr_list", "md_in_html"]
    extension_configs: dict[str, Any] = {}
    if anchors:
        extensions.insert(2, "toc")
        extension_configs["toc"] = {
            "permalink": True,
            "permalink_class": "header-link",
            "title": "Link to this section",
        }
    # Lists as people write them (a list right after a paragraph, a nested list
    # indented to its parent's text): the same as user content gets.
    md = markdown.Markdown(
        extensions=[*extensions, ListsExtension(), MediaLinksExtension(), LinearLinksExtension()],
        extension_configs=extension_configs,
    )
    # The same table scroller the hardened renderer applies (see wrap_tables).
    rendered_html = wrap_tables(md.convert(content))
    return {
        "html": rendered_html,
        "toc": getattr(md, "toc", ""),
        "toc_tokens": getattr(md, "toc_tokens", []),
    }


# Bundled docs are written to read on GitHub too, so they link to each other as
# repo-relative ``.md`` files: ``[MCP](mcp.md)``, ``../../../docs/skills/x.md``.
# Served at ``/smallstack/help/<section>/<slug>/`` such a link resolves to a 404,
# so the rendered HTML has each one rewritten (main-review PX-12).
_RELATIVE_MD_LINK = re.compile(
    r"""<a(?P<before>\s[^>]*?)?\shref="(?P<path>[^"#?:/][^"#?:]*?\.md|\.\.?/[^"#?:]*?\.md)(?P<fragment>#[^"]*)?"(?P<after>[^>]*)>"""
    r"""(?P<text>.*?)</a>""",
    re.DOTALL,
)


def _section_dirs() -> dict[Path, str]:
    """Every directory a help section is served from, mapped to its slug."""
    dirs = {CONTENT_DIR.resolve(): ""}
    for section_config in get_config().get("sections", []):
        slug = section_config.get("slug", "")
        if slug and (CONTENT_DIR / slug).is_dir():
            dirs[(CONTENT_DIR / slug).resolve()] = slug
    for slug, source in _get_app_help_sources().items():
        if slug == SMALLSTACK_SECTION_SLUG and not is_smallstack_docs_enabled():
            continue
        dirs[Path(source["dir"]).resolve()] = slug
    return dirs


def _doc_link_url(source: Path, path: str) -> str:
    """Where a repo-relative ``.md`` link in ``source`` should go on this site.

    A help page that is served here gets its help URL. Any other file in the
    repository gets ``SMALLSTACK_DOCS_SOURCE_URL`` + its repo path (the docs on
    GitHub, by default). Returns "" when neither applies; the link is then
    rendered as its text.
    """
    target = (source.parent / path).resolve()
    if not target.is_file():
        return ""
    section = _section_dirs().get(target.parent)
    if section is not None and not target.name.startswith("_"):
        url = _resolve_help_url(target.stem, section)
        if url:
            return url
    base_url = getattr(settings, "SMALLSTACK_DOCS_SOURCE_URL", "")
    if base_url:
        try:
            relative = target.relative_to(Path(settings.BASE_DIR).resolve())
        except ValueError:
            return ""
        return base_url.rstrip("/") + "/" + relative.as_posix()
    return ""


_SITE_LINK = re.compile(r"""<a\s[^>]*?href="(?P<path>/(?!/)[^"]*)"[^>]*>(?P<text>.*?)</a>""", re.DOTALL)


def _site_path_resolves(path: str) -> bool:
    """Whether a same-site link's path is a route here. Static and media files
    aren't routes, so they count as resolving (their own test checks them)."""
    from django.urls import Resolver404, resolve

    path = path.split("#", 1)[0].split("?", 1)[0]
    for prefix in (getattr(settings, "STATIC_URL", None), getattr(settings, "MEDIA_URL", None)):
        if prefix and prefix.startswith("/") and prefix != "/" and path.startswith(prefix):
            return True
    try:
        resolve(path)
    except Resolver404:
        return False
    return True


def rewrite_doc_links(rendered_html: str, source: Path) -> str:
    """Point the repo-relative ``.md`` links of a page rendered from ``source``
    at their help page, the source repository, or nowhere (see
    :func:`_doc_link_url`). A same-site link (``/about/``) to a route this
    project doesn't have, such as a page of the deletable ``apps.showcase``,
    is rendered as its text."""

    def replace(match: re.Match) -> str:
        url = _doc_link_url(source, html.unescape(match["path"]))
        if not url:
            return match["text"]
        href = html.escape(url + html.unescape(match["fragment"] or ""), quote=True)
        return f'<a{match["before"] or ""} href="{href}"{match["after"]}>{match["text"]}</a>'

    def drop_dead(match: re.Match) -> str:
        return match[0] if _site_path_resolves(html.unescape(match["path"])) else match["text"]

    return _SITE_LINK.sub(drop_dead, _RELATIVE_MD_LINK.sub(replace, rendered_html))


def get_help_page(slug: str, section: str = "") -> dict | None:
    """
    Load and render a help page by slug.

    Args:
        slug: The page slug (filename without .md)
        section: Optional section folder name

    Returns None if the page doesn't exist.
    """
    # SmallStack section gated on setting
    if section == SMALLSTACK_SECTION_SLUG and not is_smallstack_docs_enabled():
        return None

    # Resolve directory
    section_dir = _get_section_dir(section)
    if section_dir is None:
        return None

    if section:
        file_path = section_dir / f"{slug}.md"
    else:
        file_path = section_dir / f"{slug}.md"

    if not file_path.exists():
        return None

    with open(file_path, "r", encoding="utf-8") as f:
        raw_content = f.read()

    # Extract YAML frontmatter if present
    frontmatter: dict[str, Any] = {}
    content = raw_content
    if raw_content.startswith("---"):
        parts = raw_content.split("---", 2)
        if len(parts) >= 3:
            frontmatter = yaml.safe_load(parts[1]) or {}
            content = parts[2].strip()

    # Substitute variables
    content = substitute_variables(content, section)

    # Render markdown, then point its repo-relative .md links somewhere real
    rendered = render_markdown(content)
    rendered["html"] = rewrite_doc_links(rendered["html"], file_path)

    # Get page config from section or root config
    if section:
        config = get_section_config(section)
    else:
        # For root pages, check the root section in sections list
        root_config = get_config()
        root_section: dict[str, Any] = next(
            (s for s in root_config.get("sections", []) if s.get("slug") == ""),
            {},
        )
        config = {"pages": root_section.get("pages", [])}

    page_config: dict[str, Any] = next(
        (p for p in config.get("pages", []) if p.get("slug") == slug),
        {},
    )

    return {
        "slug": slug,
        "section": section,
        "title": frontmatter.get("title") or page_config.get("title") or slug.replace("-", " ").title(),
        "description": frontmatter.get("description") or page_config.get("description", ""),
        "content": rendered["html"],
        "toc": rendered["toc"],
        "toc_tokens": rendered["toc_tokens"],
        "is_faq": page_config.get("is_faq", False),
        "icon": page_config.get("icon", ""),
        "meta": frontmatter,
    }


def get_section_pages(section: str) -> list:
    """Get all pages for a specific section."""
    # SmallStack section gated on setting
    if section == SMALLSTACK_SECTION_SLUG and not is_smallstack_docs_enabled():
        return []

    # Resolve directory
    section_dir = _get_section_dir(section)
    if section_dir is None:
        return []

    if not section:
        # Root section from main config
        root_config = get_config()
        root_section: dict[str, Any] = next(
            (s for s in root_config.get("sections", []) if s.get("slug") == ""),
            {},
        )
        config = {"pages": root_section.get("pages", [])}
        folder = CONTENT_DIR
    else:
        config = get_section_config(section)
        folder = section_dir

    pages = []
    for page_config in config.get("pages", []):
        slug = page_config.get("slug")
        file_path = folder / f"{slug}.md"
        if file_path.exists():
            pages.append(
                {
                    "slug": slug,
                    "section": section,
                    "title": page_config.get("title", slug.replace("-", " ").title()),
                    "description": page_config.get("description", ""),
                    "icon": page_config.get("icon", ""),
                    "is_faq": page_config.get("is_faq", False),
                    "category": page_config.get("category", ""),
                }
            )

    return pages


def get_section_pages_grouped(section: str) -> list[dict]:
    """Group pages by category using explicit category ordering from config.

    Returns [{"category": "Getting Started", "pages": [...]}, ...]

    Ordering rules:
    1. Categories appear in the order defined in the config's `categories:` list
    2. Pages within each category keep their config order
    3. Categories referenced by pages but NOT in the list -> appended alphabetically, with warning logged
    4. Pages with no category -> ungrouped bucket at end (category="")
    5. If no `categories:` list exists -> returns single group with all pages (flat)
    """
    pages = get_section_pages(section)
    config = get_section_config(section)
    defined_categories = config.get("categories", [])

    # No categories list -> flat rendering
    if not defined_categories:
        return [{"category": "", "pages": pages}]

    # Bucket pages by category
    buckets: dict[str, list] = {}
    for page in pages:
        cat = page.get("category", "")
        buckets.setdefault(cat, []).append(page)

    defined_set = set(defined_categories)
    result = []

    # 1. Defined categories in list order
    for cat in defined_categories:
        if cat in buckets:
            result.append({"category": cat, "pages": buckets[cat]})

    # 2. Unlisted categories (referenced by pages but not in the list), alphabetically
    unlisted = sorted(cat for cat in buckets if cat and cat not in defined_set)
    for cat in unlisted:
        logger.warning(
            "Category '%s' is referenced by pages in section '%s' but not defined in the categories list.",
            cat,
            section,
        )
        result.append({"category": cat, "pages": buckets[cat]})

    # 3. Uncategorized pages at the end
    if "" in buckets:
        result.append({"category": "", "pages": buckets[""]})

    return result


def get_help_page_markdown(slug: str, section: str = "") -> dict | None:
    """The page as Markdown — frontmatter stripped, variables substituted —
    for the ``.md`` alternate every HTML help page advertises and for
    ``llms-full.txt``. Same gating and lookup as :func:`get_help_page`."""
    if section == SMALLSTACK_SECTION_SLUG and not is_smallstack_docs_enabled():
        return None
    section_dir = _get_section_dir(section)
    if section_dir is None:
        return None
    file_path = section_dir / f"{slug}.md"
    if not file_path.exists():
        return None
    raw = file_path.read_text(encoding="utf-8")
    frontmatter: dict[str, Any] = {}
    content = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            frontmatter = yaml.safe_load(parts[1]) or {}
            content = parts[2].strip()
    content = substitute_variables(content, section)
    title = frontmatter.get("title") or slug.replace("-", " ").title()
    if not content.lstrip().startswith("# "):
        content = f"# {title}\n\n{content}"
    return {
        "slug": slug,
        "section": section,
        "title": title,
        "description": frontmatter.get("description", ""),
        "markdown": content,
        "meta": frontmatter,
        "path": file_path,
    }


def get_help_bubble(slug: str, section: str = "") -> dict | None:
    """A help page as a help bubble shows it: in the modal, beside the page it
    explains (``{% help_bubble %}``). The leading ``# Title`` is dropped, since
    the modal's header carries it, and the HTML has no heading anchors.

    Two optional frontmatter keys shape the fragment's footer, both naming
    pages of the same section: ``related`` (a list of slugs: more bubbles,
    opened in place) and ``guide`` (one slug: the longer page to read next).
    Slugs that don't resolve are left out. Returns None if the page doesn't exist.
    """
    page = get_help_page_markdown(slug, section)
    if page is None:
        return None
    body = page["markdown"].lstrip()
    if body.startswith("# "):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    meta = page["meta"]

    def named(other: Any) -> dict | None:
        found = get_help_page_markdown(str(other), section) if other else None
        if found is None:
            return None
        return {
            "slug": found["slug"],
            "title": found["title"],
            "url": _resolve_help_url(found["slug"], section),
            "bubble_url": _resolve_bubble_url(found["slug"], section),
        }

    related = [n for n in (named(o) for o in meta.get("related") or []) if n]
    return {
        "slug": slug,
        "section": section,
        "title": page["title"],
        "description": page["description"],
        "content": rewrite_doc_links(render_markdown(body, anchors=False)["html"], page["path"]),
        "related": related,
        "guide": named(meta.get("guide")),
    }


def get_all_sections() -> list:
    """Get all sections with their metadata from user docs, app docs, and SmallStack."""
    config = get_config()
    sections = []

    # User sections from content/
    for section_config in config.get("sections", []):
        slug = section_config.get("slug", "")

        # Skip slugs that are provided by app sources
        app_sources = _get_app_help_sources()
        if slug in app_sources:
            logger.warning(
                f"User section '{slug}' is hidden because app "
                f"'{app_sources[slug]['app_label']}' provides it. "
                "Rename your section to avoid the conflict."
            )
            continue

        sections.append(
            {
                "slug": slug,
                "title": section_config.get("title", slug.replace("-", " ").title() if slug else "Documentation"),
                "description": section_config.get("description", ""),
                "pages": get_section_pages(slug),
            }
        )

    # Append app-contributed sections
    app_sources = _get_app_help_sources()
    for slug, source in app_sources.items():
        # SmallStack section gated on setting
        if slug == SMALLSTACK_SECTION_SLUG and not is_smallstack_docs_enabled():
            continue

        section_config = get_section_config(slug)
        if section_config:
            sections.append(
                {
                    "slug": slug,
                    "title": section_config.get("title", source["title"]),
                    "description": section_config.get("description", ""),
                    "pages": get_section_pages(slug),
                }
            )

    return sections


def get_all_pages() -> list:
    """Get all help pages across all sections in configured order."""
    pages = []
    for section in get_all_sections():
        pages.extend(section["pages"])
    return pages


def _get_app_slides_source() -> Path | None:
    """Find the first app that provides slides via help_slides_dir."""
    for app_config in apps.get_app_configs():
        slides_dir = getattr(app_config, "help_slides_dir", None)
        if slides_dir:
            slides_path = Path(app_config.path) / slides_dir
            if slides_path.is_dir():
                return slides_path
    return None


def _resolve_slides_root(content_root: str | None = None) -> Path:
    """Resolve the slides content root directory.

    If content_root is given, it's treated as relative to BASE_DIR and
    validated to be within BASE_DIR for security.
    """
    if content_root:
        base_dir = Path(settings.BASE_DIR)
        resolved = (base_dir / content_root).resolve()
        if not str(resolved).startswith(str(base_dir.resolve())):
            raise ValueError("content_root must be within BASE_DIR")
        return resolved
    # Check app-contributed slides first
    app_slides = _get_app_slides_source()
    if app_slides:
        return app_slides
    return SLIDES_DIR


def get_slides_config(content_root: str | None = None) -> dict:
    """Load _slides.yaml from the given root or default slides dir."""
    root = _resolve_slides_root(content_root)
    config_path = root / "_slides.yaml"
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {"decks": []}


def get_slide_deck(deck_slug: str, content_root: str | None = None) -> dict | None:
    """Get a single deck's config by slug."""
    config = get_slides_config(content_root)
    return next(
        (d for d in config.get("decks", []) if d.get("slug") == deck_slug),
        None,
    )


def get_deck_slides(deck_slug: str, content_root: str | None = None) -> list | None:
    """Load and render all slides for a deck.

    Returns a list of dicts with slug, title, and rendered html,
    or None if the deck doesn't exist.
    """
    deck = get_slide_deck(deck_slug, content_root)
    if deck is None:
        return None

    root = _resolve_slides_root(content_root)
    slides = []
    for slide_config in deck.get("slides", []):
        slug = slide_config.get("slug")
        file_path = root / deck_slug / f"{slug}.md"
        if file_path.exists():
            with open(file_path, "r", encoding="utf-8") as f:
                raw_content = f.read()
            content = substitute_variables(raw_content)
            rendered = render_markdown(content)
            slides.append(
                {
                    "slug": slug,
                    "title": slide_config.get("title", slug.replace("-", " ").title()),
                    "html": rendered["html"],
                }
            )
    return slides


@lru_cache(maxsize=1)
def build_search_index() -> tuple:
    """Build a search index over every bundled + user markdown doc.

    Feeds three things: the client-side help search JSON, the help-article
    FTS sync, and — on Postgres, where the help FTS index isn't built —
    the per-query fallback scan (``apps.help.search._fallback_scan``) and
    the article count.

    Each call re-reads and re-renders **all** markdown from disk, which is
    slow (~1.5s locally, several seconds on a small prod box). The docs are
    static — baked into the image — so the result is memoized. Returning a
    tuple keeps the cached value immutable. ``clear_search_index_cache()``
    (called by ``sync_help_index``) drops the cache when content changes on
    disk (dev autoreload / a fresh sync).
    """
    index = []
    for section in get_all_sections():
        for page in section["pages"]:
            page_data = get_help_page(page["slug"], page.get("section", ""))
            if page_data:
                # Strip HTML tags for plain text search
                text = re.sub(r"<[^>]+>", "", page_data["content"])
                text = html.unescape(text)
                # Limit text for performance
                index.append(
                    {
                        "slug": page["slug"],
                        "section": page.get("section", ""),
                        "title": page["title"],
                        "text": text[:2000],
                        # Resolve the canonical URL server-side so client-side
                        # search never has to guess the app's mount prefix
                        # (the app lives under /smallstack/help/, not /help/).
                        "url": _resolve_help_url(page["slug"], page.get("section", "")),
                    }
                )
    return tuple(index)


def clear_search_index_cache() -> None:
    """Drop the memoized help search index (call after docs change on disk)."""
    build_search_index.cache_clear()


def _resolve_bubble_url(slug: str, section: str) -> str:
    """Reverse the modal-fragment URL for a help page (``views.help_bubble``)."""
    from django.urls import NoReverseMatch, reverse

    try:
        if section:
            return reverse("help:section_bubble", kwargs={"section": section, "slug": slug})
        return reverse("help:bubble", kwargs={"slug": slug})
    except NoReverseMatch:
        return ""


def _resolve_help_url(slug: str, section: str) -> str:
    """Reverse the public URL for a help page (section-aware)."""
    from django.urls import NoReverseMatch, reverse

    try:
        if section:
            return reverse("help:section_detail", kwargs={"section": section, "slug": slug})
        return reverse("help:detail", kwargs={"slug": slug})
    except NoReverseMatch:
        return ""
