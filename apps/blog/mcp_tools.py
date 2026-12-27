"""Custom MCP tools for the blog.

The CRUDView flags already emit ``list_/get_/create_/update_/delete_`` for
Blog, Post and Issue, plus ``search_blog_posts``. These five fill the gaps
those cannot:

* **Publishing is not a field.** ``update_blog_post`` deliberately cannot set
  ``status`` — publishing has to render the HTML, stamp ``published_at`` and
  fire the webhook, which a generic field write would skip. So it gets a verb.
* **The runbook bridge** is the integration this app exists for, and an agent
  needs a way to discover what it may publish as well as to publish it.

Equally deliberate: **there is no send tool.** Queueing a blast to thousands
of real people is not something a tool call should be able to do, and the
subscriber models are not exposed to MCP at all — a tool that pages email
addresses into an LLM client is a data-exfiltration surface, not a feature.

Handlers are thin and sync; the ``do_*`` delegates take an explicit actor so
they are testable without an MCP dispatch context (runbook's pattern).
"""

from __future__ import annotations

from typing import Annotated, Any, NotRequired, Optional, TypedDict

from django.conf import settings

from . import permissions, service
from .models import Blog, Post

try:
    from apps.mcp.server import ToolError, tool_error
except ImportError:  # pragma: no cover - MCP app not installed downstream
    # The delegates still run (and are tested) without the MCP app; these
    # stand-ins keep their refusal shape identical to the real ones.

    class _ToolErrorDetail(TypedDict):
        code: str
        message: str
        fields: NotRequired[Any]

    class ToolError(TypedDict):  # type: ignore[no-redef]
        error: _ToolErrorDetail

    def tool_error(code: str, message: str, *, fields: Any = None) -> ToolError:  # type: ignore[misc]
        detail: _ToolErrorDetail = {"code": code, "message": message}
        if fields is not None:
            detail["fields"] = fields
        return {"error": detail}


class PostPayload(TypedDict):
    """One blog post, as every post-returning blog_* tool returns it."""

    uid: Annotated[str, "The post's stable uid; pass it as `post` to the other blog_* tools."]
    id: int
    blog: Annotated[str, "Slug of the blog the post belongs to."]
    title: str
    slug: str
    status: Annotated[str, "Lifecycle state: draft, scheduled or published."]
    published_at: Annotated[str | None, "ISO 8601 publication time; null until published."]
    url: Annotated[str | None, "Public URL; null when the public surface is off."]
    tags: list[str]
    source_document_uid: Annotated[str | None, "Runbook document uid, for a post published from one."]
    source_version: Annotated[int | None, "Runbook document version at the last sync."]


class PublishableDocument(TypedDict):
    """A runbook document the caller may publish into a blog."""

    uid: Annotated[str, "Pass as `document` to blog_publish_runbook_document."]
    key: str | None
    title: str
    runbook: Annotated[str | None, "Runbook slug; null for a standalone document."]
    version: int


class PublishableDocumentList(TypedDict):
    results: list[PublishableDocument]


def _err(exc: service.BlogServiceError) -> ToolError:
    """A service refusal as a ToolError; ``code`` is what an agent branches on."""
    if isinstance(exc, (service.BlogNotFound, service.PostNotFound)):
        code = "not_found"
    elif isinstance(exc, service.NotAuthorized):
        code = "not_permitted"
    elif isinstance(exc, service.InvalidState):
        code = "conflict"
    else:
        code = "invalid_argument"
    return tool_error(code, str(exc))


def _post_payload(post: Post) -> PostPayload:
    return {
        "uid": str(post.uid),
        "id": post.pk,
        "blog": post.blog.slug,
        "title": post.title,
        "slug": post.slug,
        "status": post.status,
        "published_at": post.published_at.isoformat() if post.published_at else None,
        "url": post.public_url or None,
        "tags": list(post.tags.values_list("name", flat=True)),
        "source_document_uid": str(post.source_document_uid) if post.source_document_uid else None,
        "source_version": post.source_version,
    }


def _resolve_post(identifier: Any, actor: Any) -> Post:
    """Find a post by uid or id, within what ``actor`` may edit."""
    qs = Post.objects.select_related("blog")
    post = None
    if isinstance(identifier, int) or (isinstance(identifier, str) and identifier.isdigit()):
        post = qs.filter(pk=int(identifier)).first()
    elif identifier:
        post = qs.filter(uid=str(identifier)).first()
    if post is None or not permissions.can_edit_post(actor, post):
        # Same answer either way: whether a post exists is not information an
        # agent without access should be able to probe for.
        raise service.PostNotFound(f"No editable post {identifier!r}.")
    return post


def _resolve_blog(slug: Any, actor: Any) -> Blog:
    blog = permissions.editable_blogs(actor).filter(slug=str(slug)).first()
    if blog is None:
        raise service.BlogNotFound(f"No blog {slug!r} you can write to.")
    return blog


# -- Testable delegates ------------------------------------------------------


def do_draft_post(
    actor: Any,
    *,
    blog: str,
    title: str,
    body_markdown: str = "",
    excerpt: str = "",
    tags: Optional[list[Any]] = None,
) -> PostPayload | ToolError:
    """Create a draft. Takes tag *names* and derives the slug and excerpt —
    the ergonomic difference between "draft a post about X" working and not."""
    try:
        target = _resolve_blog(blog, actor)
        post = service.create_post(
            target,
            title=title,
            body_markdown=body_markdown,
            excerpt=excerpt,
            tags=[str(t) for t in (tags or [])],
            actor=actor,
        )
    except service.BlogServiceError as exc:
        return _err(exc)
    return _post_payload(post)


def do_publish_post(actor: Any, *, post: Any) -> PostPayload | ToolError:
    try:
        resolved = service.publish_post(_resolve_post(post, actor), actor=actor)
    except service.BlogServiceError as exc:
        return _err(exc)
    return _post_payload(resolved)


def do_unpublish_post(actor: Any, *, post: Any) -> PostPayload | ToolError:
    try:
        resolved = service.unpublish_post(_resolve_post(post, actor), actor=actor)
    except service.BlogServiceError as exc:
        return _err(exc)
    return _post_payload(resolved)


def do_list_publishable_documents(
    actor: Any, *, runbook: Optional[str] = None, query: Optional[str] = None, limit: int = 50
) -> PublishableDocumentList:
    """The read half of the bridge, so an agent can discover what it may
    publish instead of guessing runbook keys."""
    qs = service.publishable_documents(actor)
    if runbook:
        qs = qs.filter(runbook__slug=runbook)
    if query:
        qs = qs.filter(title__icontains=query)
    return {
        "results": [
            {
                "uid": str(doc.uid),
                "key": doc.key,
                "title": doc.title,
                "runbook": doc.runbook.slug if doc.runbook_id and doc.runbook else None,
                "version": doc.version,
            }
            for doc in qs.order_by("title")[: max(1, min(int(limit or 50), 200))]
        ]
    }


def do_publish_runbook_document(
    actor: Any,
    *,
    document: str,
    blog: str,
    slug: str = "",
    status: str = "draft",
    sync: str = "manual",
) -> PostPayload | ToolError:
    """Publish a runbook document into a blog.

    Resolution goes through ``runbook.service`` + ``runbook.permissions``, so
    an agent cannot publish a document its own token could not read.
    """
    try:
        target = _resolve_blog(blog, actor)
        post = service.publish_document(document, target, slug=slug, status=status, sync=sync, actor=actor)
    except service.BlogServiceError as exc:
        return _err(exc)
    return _post_payload(post)


def do_resync_post(actor: Any, *, post: Any, force: bool = True) -> PostPayload | ToolError:
    try:
        resolved = service.resync_post(_resolve_post(post, actor), actor=actor, force=force)
    except service.BlogServiceError as exc:
        return _err(exc)
    return _post_payload(resolved)


# -- MCP registration (only when the SmallStack MCP app is present) ----------

try:
    from apps.mcp.server import current_context, tool
    from apps.smallstack.token_groups import needs
except ImportError:  # pragma: no cover - MCP app not installed downstream

    def register_blog_tools() -> None:
        """No-op — the SmallStack MCP app isn't installed."""

else:

    def _actor() -> Any:
        return current_context().user

    # Named handlers, not lambdas: ``tool`` derives each outputSchema from the
    # handler's return annotation (apps.mcp.typed_output).

    def _draft_handler(args: dict[str, Any]) -> PostPayload | ToolError:
        return do_draft_post(
            _actor(),
            blog=args.get("blog", ""),
            title=args.get("title", ""),
            body_markdown=args.get("body_markdown", ""),
            excerpt=args.get("excerpt", ""),
            tags=args.get("tags") or [],
        )

    def _publish_handler(args: dict[str, Any]) -> PostPayload | ToolError:
        return do_publish_post(_actor(), post=args.get("post"))

    def _unpublish_handler(args: dict[str, Any]) -> PostPayload | ToolError:
        return do_unpublish_post(_actor(), post=args.get("post"))

    def _list_publishable_handler(args: dict[str, Any]) -> PublishableDocumentList:
        return do_list_publishable_documents(
            _actor(),
            runbook=args.get("runbook"),
            query=args.get("query"),
            limit=int(args.get("limit") or 50),
        )

    def _publish_document_handler(args: dict[str, Any]) -> PostPayload | ToolError:
        return do_publish_runbook_document(
            _actor(),
            document=args.get("document", ""),
            blog=args.get("blog", ""),
            slug=args.get("slug", ""),
            status=args.get("status") or "draft",
            sync=args.get("sync") or "manual",
        )

    def _resync_handler(args: dict[str, Any]) -> PostPayload | ToolError:
        return do_resync_post(_actor(), post=args.get("post"), force=bool(args.get("force", True)))

    _POST_REF = {
        "post": {
            "type": "string",
            "description": "Post uid (preferred) or numeric id.",
        }
    }

    def register_blog_tools() -> None:
        """Register the ``blog_*`` tools. Idempotent — ``tool`` dedups by name."""
        tool(
            "blog_draft_post",
            "Create a DRAFT blog post from markdown. Takes tag names and derives the "
            "slug and excerpt. Publishing is a separate step — call blog_publish_post.",
            {
                "type": "object",
                "properties": {
                    "blog": {"type": "string", "description": "Blog slug to write into."},
                    "title": {"type": "string", "description": "Post title."},
                    "body_markdown": {"type": "string", "description": "Markdown body."},
                    "excerpt": {
                        "type": "string",
                        "description": "Summary for lists and feeds; derived when omitted.",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tag names; created in this blog if new.",
                    },
                },
                "required": ["blog", "title"],
            },
            limited_gate=needs("smallstack_blog.add_post"),
            write=True,
        )(_draft_handler)

        tool(
            "blog_publish_post",
            "Publish a draft so it is visible to readers. A plain update cannot do this: "
            "publishing renders the HTML, stamps the publication time and fires the "
            "webhook, so it is its own verb.",
            {"type": "object", "properties": dict(_POST_REF), "required": ["post"]},
            limited_gate=needs("smallstack_blog.change_post"),
            write=True,
        )(_publish_handler)

        tool(
            "blog_unpublish_post",
            "Return a published post to draft, removing it from the public site and feeds.",
            {"type": "object", "properties": dict(_POST_REF), "required": ["post"]},
            limited_gate=needs("smallstack_blog.change_post"),
            write=True,
        )(_unpublish_handler)

        tool(
            "blog_list_publishable_documents",
            "List runbook documents you may publish into a blog. Use this to find a "
            "document's uid before calling blog_publish_runbook_document.",
            {
                "type": "object",
                "properties": {
                    "runbook": {"type": "string", "description": "Limit to one runbook slug."},
                    "query": {"type": "string", "description": "Case-insensitive title filter."},
                    "limit": {"type": "integer", "default": 50},
                },
            },
            limited_gate=needs("smallstack_runbook.view_document"),
            requires_access="readonly",
        )(_list_publishable_handler)

        tool(
            "blog_publish_runbook_document",
            "Publish a runbook document into a blog as a post. Frontmatter title and "
            "description become the post's title and excerpt. sync=auto keeps the post "
            "following the runbook page; manual leaves it yours to edit.",
            {
                "type": "object",
                "properties": {
                    "document": {"type": "string", "description": "Runbook document uid."},
                    "blog": {"type": "string", "description": "Blog slug to publish into."},
                    "slug": {"type": "string", "description": "Optional post slug."},
                    "status": {
                        "type": "string",
                        "enum": ["draft", "published"],
                        "default": "draft",
                        "description": "Draft by default — review before it goes live.",
                    },
                    "sync": {
                        "type": "string",
                        "enum": ["manual", "auto"],
                        "default": "manual",
                    },
                },
                "required": ["document", "blog"],
            },
            limited_gate=needs(
                "smallstack_blog.add_post", "smallstack_blog.change_post", "smallstack_runbook.view_document"
            ),
            write=True,
        )(_publish_document_handler)

        tool(
            "blog_resync_post",
            "Pull the latest runbook content into a post that was published from a runbook document.",
            {
                "type": "object",
                "properties": {
                    **_POST_REF,
                    "force": {"type": "boolean", "default": True},
                },
                "required": ["post"],
            },
            limited_gate=needs("smallstack_blog.change_post", "smallstack_runbook.view_document"),
            write=True,
        )(_resync_handler)

    # Register at import time so the tools are present at startup. The switch takes the
    # routes away; this module is imported whatever it says.
    if getattr(settings, "SMALLSTACK_BLOG_ENABLED", True):
        register_blog_tools()
