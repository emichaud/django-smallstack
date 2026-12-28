"""Register search MCP tools.

For every CRUDView with ``enable_search = True``, register a
``search_<plural>(query, limit)`` tool with the MCP server. Also
register per-variant tools if the view implements SearchBuilder
(e.g., ``search_tickets_default``, ``search_tickets_summary``).
Register a cross-model ``search_all(query, limit_per_model)`` tool so
Claude can find anything matching across the whole site.

Tools follow the same plain-function handler shape as the factory tools
(see ``apps/mcp/factory.py``). The MCP server's TOOL_REGISTRY is a
process-level dict, so we just call ``tool(...)`` at startup time from
``SearchConfig.ready()``.

If ``apps.mcp`` isn't installed (downstream project chose to disable
MCP), the import is guarded and we silently skip — the search backend
still works for HTML + REST.

Security
--------
Every search MCP handler now pulls the calling token's user from the
MCP context (``current_context().user``) and feeds it to the registry's
access gate. Before v0.11.9 the handlers called ``backend.query()`` /
``search_all()`` directly with no user, which bypassed the
``search_access`` gate that the HTTP surface enforced — a non-staff
caller with a readonly token could pull rows from a STAFF-tier view
(the v0.11.8 round-2 audit §3.3 ``search_users`` leak). The fix mirrors
the web search path: STAFF-tier views deny non-staff callers, AUTH-tier
views accept any authenticated, ANONYMOUS-tier always passes, and
``search_visibility`` callbacks still scope rows per user.

Help docs remain always-visible (intentionally — they are
documentation).
"""

from __future__ import annotations

import logging
from typing import Any

from .registry import all_views
from .registry import search_all as _search_all

logger = logging.getLogger(__name__)


def _tool_name_for(view, variant: str = "default") -> str:
    """Generate MCP tool name, including variant if not default.

    Args:
        view: The IndexedView
        variant: Output variant name (default "default")

    Returns:
        Tool name like "search_tickets" or "search_tickets_summary"
    """
    custom = getattr(view.view_cls, "mcp_tool_noun_plural", None)
    if custom:
        base_name = f"search_{custom}"
    else:
        plural = str(view.model._meta.verbose_name_plural).lower().replace(" ", "_")
        base_name = f"search_{plural}"

    # Only append variant if it's not the default
    if variant and variant != "default":
        base_name = f"{base_name}_{variant}"

    return base_name


def _late_view_hook(view) -> None:
    """Registry hook: register the MCP tool for a view registered after ready()."""
    register_search_tools(only_view=view)


#: outputSchema shared by every search tool: each returns ``{"results": [...]}``
#: plus a few optional keys. A hit is ``SearchHit.as_dict()``, whose base keys a
#: view's ``transform_hit`` variant may override or extend with anything (the
#: documented contract, see builder.py), so the hit's keys are named for the
#: model but not typed: a variant returning its own ``id``/``title`` is valid.
SEARCH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "model_label": {"description": "The matched row's model, as 'app_label.Model'."},
                    "model_verbose": {"description": "The model's display name."},
                    "object_id": {"description": "The matched row's id (0 for a help article)."},
                    "display": {"description": "The row's title."},
                    "subtitle": {"description": "A secondary line."},
                    "snippet": {"description": "Text around the matched terms."},
                    "url": {"description": "Where the row lives, when it has a page."},
                    "rank": {"description": "Relevance; higher is better, comparable within one backend."},
                },
                "additionalProperties": True,
            },
        },
        "backend": {"type": "string", "description": "The search backend that answered."},
        "variant": {"type": "string", "description": "The result variant used."},
        "mode": {"type": "string", "description": "Retrieval mode (search_help_docs: 'lexical')."},
        "denied": {"type": "boolean", "description": "True when the caller may not search this model."},
        "reason": {"type": "string", "description": "Why the search was denied."},
    },
    "required": ["results"],
}


def register_search_tools(only_view=None) -> int:
    """Register search MCP tools. Called from ``SearchConfig.ready()``.

    With ``only_view`` set, registers tools for that one view — used as a
    ``registry`` hook so views registered *after* this app's ready() (from
    a later app in INSTALLED_APPS, e.g. a downstream package) still get
    their per-model tools. Returns the number of tools registered.
    """
    try:
        from apps.mcp.server import tool
        from apps.smallstack.token_groups import holds_anything
    except Exception:
        logger.info("apps.mcp not available — skipping search MCP tools")
        return 0

    count = 0

    # Per-CRUDView search_<plural> tools (everything registered so far, or just
    # one view when invoked as a late-registration hook).
    for view in ([only_view] if only_view is not None else all_views()):
        # Generate tools for each variant if view has SearchBuilder
        variants: dict[str, Any] = {}
        if view.has_search_builder and hasattr(view.view_cls, 'get_search_variants'):
            try:
                variants = view.view_cls().get_search_variants() or {}
            except Exception:
                logger.exception("Failed to get variants for %s", view.model_label)

        # Default to just "default" variant if no variants defined
        if not variants:
            variants = {"default": f"Search {view.model_verbose}"}

        # Generate a tool for each variant
        for variant_name, variant_desc in variants.items():
            tool_name = _tool_name_for(view, variant_name)
            description = (
                f"Search {view.model_verbose} ({variant_name}) by free-text query. "
                f"{variant_desc} "
                f"Fields: {', '.join(view.fields)}. "
                f"Returns ranked matches. Use this when searching "
                f"over {view.model_verbose}."
            )

            def _handler(args: dict, *, _view=view, _variant=variant_name):
                query = (args.get("query") or "").strip()
                limit = int(args.get("limit") or 10)
                if not query:
                    return {"results": []}

                # Apply the same access gate the web /search/ + /smallstack/search/
                # pages get from the registry. Pull the caller from the MCP
                # context — for an MCP request this is the user the API token
                # was minted for. If the view's search_access tier is above
                # the caller's identity, deny without running the query.
                from apps.mcp.server import current_context

                from .backends import get_backend
                from .registry import _bypasses_visibility, _user_can_see

                ctx = current_context()
                user = getattr(ctx, "user", None)
                if not _user_can_see(_view, user):
                    return {
                        "results": [],
                        "denied": True,
                        "reason": (
                            f"Access to {_view.model_label} requires "
                            f"search_access >= {_view.access} (and its view permission "
                            f"when the view checks model permissions); "
                            f"this token's user does not satisfy that."
                        ),
                    }

                backend = get_backend()
                hits = backend.query(_view, query, limit, variant=_variant)

                # Run search_visibility for non-staff callers — same fail-safe
                # semantics as registry.search_all (a raising callback drops
                # every hit rather than leaking the unfiltered set).
                if hits and not _bypasses_visibility(_view, user) and _view.visibility is not None:
                    try:
                        hit_ids = [h.object_id for h in hits]

                        qs = _view.model.objects.filter(pk__in=hit_ids)
                        qs = _view.visibility(qs, user)
                        visible_ids = set(qs.values_list("pk", flat=True))
                        hits = [h for h in hits if h.object_id in visible_ids]
                    except Exception:
                        logger.exception(
                            "search_visibility failed for %s — dropping all hits",
                            _view.model_label,
                        )
                        hits = []

                return {"results": [h.as_dict() for h in hits], "backend": backend.name, "variant": _variant}

            # Hide the tool from tools/list for callers whose ``search_access``
            # tier on the underlying view doesn't admit them. Without this the
            # tool is visible-but-non-functional — non-staff callers see
            # search_users in their tools/list and get ``{"denied": true}`` on
            # call. The handler still applies the gate at call time (defense
            # in depth); this is the listing-side mirror.
            def _is_visible(user, *, _view=view):
                from .registry import _user_can_see
                return _user_can_see(_view, user)

            try:
                tool(
                    tool_name,
                    description,
                    input_schema={
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "The search text."},
                            "limit": {
                                "type": "integer",
                                "description": "Max results (default 10).",
                                "default": 10,
                            },
                        },
                        "required": ["query"],
                    },
                    requires_access="readonly",
                    visible_to=_is_visible,
                    limited_gate=_is_visible,  # asks a limited token for the model's view permission
                    output_schema=SEARCH_OUTPUT_SCHEMA,
                )(_handler)
                count += 1
            except Exception:
                logger.exception("Failed to register MCP tool %r", tool_name)

    # Per-view work is done. When invoked as a late-registration hook we stop
    # here — search_help / search_all are site-level and registered once.
    if only_view is not None:
        return count

    # First full run: subscribe a hook so any *future* per-model registration
    # (e.g. from a downstream app's ready()) also gets its tool. This is what
    # makes tool registration independent of INSTALLED_APPS ordering.
    from .registry import add_register_hook

    add_register_hook(_late_view_hook)

    # search_help — bundled-docs RAG. Always registered (the help system
    # always exists in a SmallStack clone).
    try:
        tool(
            "search_help",
            (
                "Search SmallStack's bundled help documentation (apps/smallstack/docs/) "
                "by free-text query. Returns matching articles with a title, section, "
                "snippet, and URL. Use this when the user asks how to configure, use, "
                "or extend SmallStack — for example: 'how do I add a custom palette?', "
                "'what's the MCP setup?', 'how does the search system work?'."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search text."},
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 10).",
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
            limited_gate=holds_anything,
            requires_access="readonly",
            output_schema=SEARCH_OUTPUT_SCHEMA,
        )(_search_help_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register search_help MCP tool")

    # search_help_docs — passage-level (RAG) retrieval over the same bundled
    # docs. Where search_help returns whole ARTICLES ("take me to the page"),
    # this returns focused, cited PASSAGES ("here's the exact paragraph, and
    # where it came from") — the right shape for answering a question by
    # quoting the docs. Same access tier; help docs are always visible.
    try:
        tool(
            "search_help_docs",
            (
                "Retrieve focused, cited PASSAGES from SmallStack's bundled help "
                "documentation to answer a how-to question. Unlike search_help "
                "(which returns whole articles), each result here is a single "
                "doc section with its heading trail as the citation, its text "
                "snippet, and a URL — ready to quote back to the user. Prefer "
                "this for questions like 'how do I add a custom palette?', "
                "'how does the MCP OAuth flow work?', 'why is my page brown on "
                "the orange palette?'. Give it KEYWORDS, not a full sentence — "
                "it is keyword (lexical) retrieval, so 'orange palette hard-coded "
                "color' beats 'how do I stop my page looking brown'."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keyword search text (not a full sentence).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max passages to return (default 5).",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
            limited_gate=holds_anything,
            requires_access="readonly",
            output_schema=SEARCH_OUTPUT_SCHEMA,
        )(_search_help_docs_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register search_help_docs MCP tool")

    # Cross-model tool — always registered if MCP is on, even with zero
    # indexed views (returns an empty list rather than 404).
    try:
        tool(
            "search_all",
            (
                "Search every indexed model in the SmallStack site by free-text "
                "query. Returns ranked matches grouped across models. Use this "
                "when the user wants 'anything about X' without specifying which "
                "model. Per-model dedicated search_<plural> tools give the same "
                "results scoped to one model."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search text."},
                    "limit_per_model": {
                        "type": "integer",
                        "description": "Max results per indexed model (default 5).",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
            limited_gate=holds_anything,
            requires_access="readonly",
            output_schema=SEARCH_OUTPUT_SCHEMA,
        )(_search_all_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register search_all MCP tool")

    return count


def _search_all_handler(args: dict):
    query = (args.get("query") or "").strip()
    limit = int(args.get("limit_per_model") or 5)
    if not query:
        return {"results": []}
    from apps.mcp.server import current_context

    ctx = current_context()
    user = getattr(ctx, "user", None)
    # Pass the caller into the registry's access gate. STAFF-tier views
    # are filtered out for non-staff callers; visibility callbacks scope
    # rows. ``search_all`` was already user-aware (see registry.py); this
    # just feeds it the right identity instead of None (trusted-internal).
    hits = _search_all(query, limit, user=user)
    return {"results": [h.as_dict() for h in hits]}


def _search_help_handler(args: dict):
    query = (args.get("query") or "").strip()
    limit = int(args.get("limit") or 10)
    if not query:
        return {"results": []}
    try:
        from apps.help.search import search_help_articles
    except Exception:
        return {"results": [], "error": {"code": "unsupported", "message": "apps.help not installed"}}
    hits = search_help_articles(query, limit)
    return {"results": [h.as_dict() for h in hits]}


def _search_help_docs_handler(args: dict):
    query = (args.get("query") or "").strip()
    limit = int(args.get("limit") or 5)
    if not query:
        return {"results": []}
    try:
        from apps.help.search import search_help_chunks
    except Exception:
        return {"results": [], "error": {"code": "unsupported", "message": "apps.help not installed"}}
    hits = search_help_chunks(query, limit)
    # as_dict() carries the heading_path/source/section from SearchHit.extra,
    # so the calling model gets the citation trail alongside the snippet.
    return {"results": [h.as_dict() for h in hits], "mode": "lexical"}
