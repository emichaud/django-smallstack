"""MCP server registry: singleton Server, @tool decorator, per-request ToolContext.

The HTTP layer (views.py) reads TOOL_REGISTRY for tools/list and dispatches
through TOOL_HANDLERS for tools/call. Tool callbacks read `current_context()`
to get the authenticated user/token, set by views.py before invoking.
"""

from __future__ import annotations

import functools
import inspect
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Iterator, NotRequired, Optional, Protocol, TypedDict, Union

from apps.smallstack.model_permissions import PermissionGate

logger = logging.getLogger(__name__)


# No MCP SDK object lives here. SmallStack speaks the protocol itself — the
# JSON-RPC envelope, initialize/tools-list/tools-call dispatch, and OAuth are
# plain Django in `views.py`, served by gunicorn like every other route. The
# `mcp` SDK used to be imported here for a singleton `Server` that nothing ever
# read; removing it also drops pydantic/starlette/uvicorn/httpx/jsonschema from
# the install. `MCP_SERVER_NAME` is still used — views.py reports it in the
# `initialize` response.


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------


@dataclass
class ToolDef:
    """Tool metadata. The handler is stored separately in TOOL_HANDLERS."""

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})
    write: bool = False
    requires_access: Optional[str] = None  # "readonly" | "staff" | "auth" | None
    # Optional callable applied at tools/list time. ``(user) -> bool``.
    # When set and it returns False, the tool is hidden from that user's
    # tools/list response. Useful for tools where the access decision
    # isn't expressible as a flat ``requires_access`` level — the search
    # MCP tools (round-2 audit §3.3) gate by the underlying view's
    # ``search_access`` tier, which check_tool_access can't see. Without
    # this hook the tool was visible-but-non-functional to non-staff
    # callers — they saw ``search_users`` in the list and got
    # ``{"denied": true}`` on call. Returning False here hides it
    # from the list AND tools/call's existing check_tool_access still
    # gates the call itself (defense in depth).
    visible_to: Optional[Callable[[Any], bool]] = None
    # Emitted verbatim as the tool's ``_meta`` in tools/list. The MCP Apps
    # extension reads ``_meta.ui.resourceUri`` here to find the interactive
    # view a host renders for this tool's result; see ``ui_meta()``.
    meta: Optional[dict[str, Any]] = None
    # JSON Schema for the tool's success result, emitted as ``outputSchema``
    # (MCP 2025-06-18). Root must be ``{"type": "object", ...}``. Clients
    # validate ``structuredContent`` against it and THROW on a mismatch (the
    # TypeScript SDK even on error results), so declare only what every
    # success genuinely satisfies; the dispatcher sends refusals as text only
    # for these tools. Test settings turn on ``MCP_VALIDATE_OUTPUT_SCHEMAS``,
    # which checks every call the suite makes against the declared schema.
    output_schema: Optional[dict[str, Any]] = None
    # ``(unknown_names) -> str``: advice the dispatcher adds when it refuses an
    # argument the schema doesn't take ("" for none). A dataset tool says how
    # its primary key filters, as its Python and REST refusals do.
    unknown_argument_hint: Optional[Callable[[list[str]], str]] = None
    # The tool's own MCP annotations (``destructiveHint``, ``idempotentHint``,
    # ``openWorldHint``, ``title``) over the ones ``write`` implies; see
    # ``tool_annotations()``. ``readOnlyHint`` always follows ``write``.
    annotations: Optional[dict[str, Any]] = None
    # The Django permission(s) a caller must hold, or ``callable(request)``
    # (only ``.user`` is set): asked of every token, at list and call time. A
    # group-limited token can't use a tool that declares none.
    permission: Optional[PermissionGate] = None
    # ``(user) -> bool``, asked of a group-limited token only: for a tool whose
    # handler already decides for everyone else (a CRUDView's, the bundled ones).
    limited_gate: Optional[Callable[[Any], bool]] = None
    # ``(user) -> bool``: whether the tool exists at all for this user. For a
    # tool whose name names something only some people may know about (a
    # scoped dataset's ``query_dataset_<key>``): False and the tool is absent
    # for them everywhere: not listed, not suggested by an unknown tool's "did
    # you mean", and calling it answers "Unknown tool" exactly as for a name
    # nobody registered. Fails closed (an exception = absent).
    exists_for: Optional[Callable[[Any], bool]] = None


def tool_exists_for(td: ToolDef, user: Any) -> bool:
    """Whether *td* exists for *user* (``ToolDef.exists_for``)."""
    if td.exists_for is None:
        return True
    try:
        return bool(td.exists_for(user))
    except Exception:  # noqa: BLE001 -- fail closed: absent, as for an unknown name
        logger.exception("MCP tool %r exists_for callback raised; treating it as absent", td.name)
        return False


def tools_for(user: Any) -> dict[str, ToolDef]:
    """``{name: ToolDef}`` of the registered tools that exist for *user*
    (``ToolDef.exists_for``): what any page or answer naming tools may name."""
    return {name: td for name, td in TOOL_REGISTRY.items() if tool_exists_for(td, user)}


def tool_annotations(td: ToolDef) -> dict[str, Any]:
    """The ``annotations`` tools/list sends for ``td`` (MCP 2025-03-26 on): hints
    a host uses to auto-approve a call or ask first (T3-10). A tool that writes
    nothing is ``readOnlyHint: true``; one that writes is ``readOnlyHint: false``
    and, unless it says otherwise, ``destructiveHint: true`` (the spec's own
    default). Generated tools say more: a create isn't destructive, an update
    or a delete is idempotent. ``readOnlyHint`` comes from ``write``, never from
    the tool's own annotations, so a write tool can't be listed as a read: the
    flag is the one the rate limit and a read-only token's refusal use."""
    if not td.write:
        return {"readOnlyHint": True}
    notes: dict[str, Any] = {"readOnlyHint": False, "destructiveHint": True}
    notes.update({k: v for k, v in (td.annotations or {}).items() if k != "readOnlyHint"})
    return notes


class ToolErrorDetail(TypedDict):
    code: str  # the stable, branchable part: not_found, not_permitted, invalid_argument, …
    message: str
    fields: NotRequired[Any]  # per-field validation errors, when there are any


class ToolError(TypedDict):
    """A tool's refusal. Any top-level ``error`` makes the dispatcher set
    ``isError``; for a tool with an outputSchema the refusal goes out as text
    only. Annotate a handler ``-> MyResult | ToolError``: the schema is derived
    from ``MyResult`` alone (``apps.mcp.typed_output``)."""

    error: ToolErrorDetail


#: Every ``code`` a refusal may carry (docs/skills/mcp/write-a-custom-tool.md).
#: Closed: a test fails for a shipped tool that sends any other.
REFUSAL_CODES = frozenset(
    {
        # general, for any tool
        "invalid_argument",
        "not_found",
        "not_permitted",
        "validation_error",
        "conflict",
        "unsupported",
        "rate_limited",
        # the approval tools' outcomes an agent acts on differently
        "not_eligible",
        "too_many_pending",
        "disabled",
        "unknown_kind",
        "bad_target",
        "bad_assignees",
        "bad_permission",
        "reason_required",
        "directory_managed",
        "unchanged",
    }
)


def tool_error(code: str, message: str, *, fields: Any = None) -> ToolError:
    """Build a ``ToolError``. ``code`` is what an agent branches on."""
    detail: ToolErrorDetail = {"code": code, "message": message}
    if fields is not None:
        detail["fields"] = fields
    return {"error": detail}


class OutputSchemaMismatch(AssertionError):
    """A tool's success result broke its declared outputSchema (test settings only)."""


#: Schema'd tools a call actually reached while MCP_VALIDATE_OUTPUT_SCHEMAS was
#: on, i.e. whose schema the test run proved. The root conftest reports the rest.
VALIDATED_TOOLS: set[str] = set()


def output_mismatch(schema: dict[str, Any], value: Any) -> str | None:
    """Why ``value`` breaks ``schema``, or None. Needs the dev-only jsonschema."""
    if not isinstance(value, dict):
        return f"returned {type(value).__name__}, but a tool with an outputSchema must return an object"
    import jsonschema

    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(value))
    if error is None:
        return None
    where = "/".join(str(p) for p in error.absolute_path) or "(root)"
    return f"at {where}: {error.message}"


def _check_result(name: str, schema: dict[str, Any], value: Any) -> None:
    # A refusal ({"error": ...}) is sent as text only, so the schema never sees it.
    if isinstance(value, dict) and value.get("error"):
        return
    VALIDATED_TOOLS.add(name)
    mismatch = output_mismatch(schema, value)
    if mismatch:
        raise OutputSchemaMismatch(f"MCP tool {name!r} broke its outputSchema {mismatch}")


def _validating(name: str, schema: dict[str, Any], fn: ToolHandler) -> ToolHandler:
    """Wrap ``fn`` so every result is checked against ``schema``.

    Only under ``MCP_VALIDATE_OUTPUT_SCHEMAS`` (test settings). On the handler,
    not in the dispatcher, so a test that calls the tool function directly
    proves the schema as surely as one that goes through /mcp. Clients that
    validate (both official SDKs) reject a mismatching result outright.
    """
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def checked_async(*args: Any, **kwargs: Any) -> Any:
            value = await fn(*args, **kwargs)
            _check_result(name, schema, value)
            return value

        return checked_async

    @functools.wraps(fn)
    def checked(*args: Any, **kwargs: Any) -> Any:
        value = fn(*args, **kwargs)
        _check_result(name, schema, value)
        return value

    return checked


# Module-level registries — populated by @tool, read by views.py + factory.
TOOL_REGISTRY: dict[str, ToolDef] = {}
# A handler is a plain ``def`` (the norm: every bundled tool) or an ``async def``.
# views.py runs a coroutine handler through ``async_to_sync`` so its
# ``sync_to_async`` ORM work still lands on the request's thread + connection.
ToolHandler = Callable[[dict[str, Any]], Union[Any, Awaitable[Any]]]
TOOL_HANDLERS: dict[str, ToolHandler] = {}


def tool(
    name: str,
    description: str,
    input_schema: dict[str, Any] | None = None,
    *,
    write: bool = False,
    requires_access: str | None = None,
    visible_to: Callable[[Any], bool] | None = None,
    meta: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    unknown_argument_hint: Callable[[list[str]], str] | None = None,
    annotations: dict[str, Any] | None = None,
    permission: PermissionGate | None = None,
    limited_gate: Callable[[Any], bool] | None = None,
    exists_for: Callable[[Any], bool] | None = None,
) -> Callable[[Callable], Callable]:
    """Register a tool callback with the MCP server.

    Usage:
        @tool("today", "Return today's local date and weekday.")
        def today(args: dict) -> dict:
            ctx = current_context()
            return {"date": ..., "user": ctx.user.username}

    Write handlers as a plain ``def`` and call the ORM directly. The endpoint
    is served by a WSGI thread that blocks on the result either way, so
    ``async def`` buys no concurrency; it is still accepted (dispatched via
    ``async_to_sync``) for a tool that genuinely awaits external I/O.

    Idempotent: registering the same name twice logs a warning and keeps
    the first registration (so the factory can be re-run safely).

    ``output_schema`` declares the shape of a successful result (see
    ``ToolDef.output_schema``); the handler must then return a dict. Without
    it, a handler annotated ``-> MyResult`` or ``-> MyResult | ToolError``
    (``MyResult`` a TypedDict) gets the schema derived from that annotation:
    see ``apps.mcp.typed_output``.

    ``annotations`` adds MCP hints to the ones ``write`` implies
    (``tool_annotations``): ``{"destructiveHint": False}`` for a write that
    only adds, ``{"idempotentHint": True}`` for one that is safe to repeat.

    ``permission`` names the Django permission(s) the caller needs
    (``"tickets.change_ticket"``, a list, or ``callable(request)``).
    ``limited_gate`` (``token_groups.needs("tickets.change_ticket")``) asks it
    only of a token limited to groups, leaving everyone else to the handler's
    own checks. Declare one: a tool with neither refuses every limited token.

    ``exists_for`` (``(user) -> bool``) makes the tool absent for a user it
    refuses: unlisted, never suggested, and "Unknown tool" when called (see
    ``ToolDef.exists_for``). For a tool whose very name would tell someone
    what another scope has.
    """
    if output_schema is not None and output_schema.get("type") != "object":
        raise ValueError(f"MCP tool {name!r}: output_schema must have type 'object' at its root")

    def decorator(fn: ToolHandler) -> Callable:
        if name in TOOL_REGISTRY:
            logger.warning("MCP tool %r already registered — skipping duplicate", name)
            return fn
        from django.conf import settings

        from .typed_output import output_schema_from_annotation

        schema = output_schema
        if schema is None:
            schema = output_schema_from_annotation(getattr(fn, "__wrapped__", fn))
        if schema is not None and getattr(settings, "MCP_VALIDATE_OUTPUT_SCHEMAS", False):
            if getattr(fn, "__wrapped_output_schema__", None) is None:
                fn = _validating(name, schema, fn)
                fn.__wrapped_output_schema__ = schema  # type: ignore[attr-defined]
        TOOL_REGISTRY[name] = ToolDef(
            name=name,
            description=description,
            input_schema=input_schema or {"type": "object", "properties": {}},
            write=write,
            requires_access=requires_access,
            visible_to=visible_to,
            meta=meta,
            output_schema=schema,
            unknown_argument_hint=unknown_argument_hint,
            annotations=annotations,
            permission=permission,
            limited_gate=limited_gate,
            exists_for=exists_for,
        )
        TOOL_HANDLERS[name] = fn
        logger.debug("MCP registered tool %r (write=%s, requires=%s)", name, write, requires_access)
        return fn

    return decorator


# ---------------------------------------------------------------------------
# MCP Apps: interactive views a host renders for a tool's result
# ---------------------------------------------------------------------------
#
# The MCP Apps extension (SEP-1865, ``io.modelcontextprotocol/ui``) lets a tool
# name a ``ui://`` resource in its ``_meta``. A host that supports it fetches
# the resource with ``resources/read`` and shows the HTML in a sandboxed iframe
# beside the tool result; the page talks to the host over postMessage JSON-RPC
# (``ui/initialize``, ``ui/notifications/tool-result``, ``tools/call`` …), and
# every ``tools/call`` it makes comes back here through the host, under the
# same token and the same access checks as a call the model makes. A host
# without the extension ignores ``_meta`` and shows the text result as before.
#
# The HTML is served to the host, not to a browser tab of ours, so SmallStack's
# CSP does not apply to it: it must be self-contained (inline script + style),
# and the host's sandbox CSP governs what it may load.

MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


@dataclass
class UiResource:
    """A ``ui://`` resource served through resources/list + resources/read."""

    uri: str
    name: str
    description: str
    render: Callable[[], str]
    # ``_meta.ui`` on the resource contents: ``csp`` (connectDomains /
    # resourceDomains the page needs; omit for a self-contained page) and
    # ``prefersBorder``.
    ui: dict[str, Any] = field(default_factory=dict)


UI_RESOURCES: dict[str, UiResource] = {}


def register_ui_resource(
    uri: str,
    name: str,
    description: str,
    render: Callable[[], str],
    *,
    ui: dict[str, Any] | None = None,
) -> UiResource:
    """Register an MCP App view. Idempotent by ``uri`` (first one wins)."""
    if not uri.startswith("ui://"):
        raise ValueError(f"MCP App resource URIs must use the ui:// scheme, got {uri!r}")
    if uri not in UI_RESOURCES:
        UI_RESOURCES[uri] = UiResource(uri=uri, name=name, description=description, render=render, ui=ui or {})
    return UI_RESOURCES[uri]


def ui_meta(resource_uri: str, *, visibility: list[str] | None = None) -> dict[str, Any]:
    """The tool ``_meta`` that links a tool to its MCP App view.

    ``visibility`` is the host-side hint: ``["model", "app"]`` (the default) lists
    the tool for the model and lets the view call it; ``["app"]`` hides it from
    the model. It is a hint the HOST honours; the server cannot tell a view's
    ``tools/call`` from the model's, so it is never an access control. The legacy
    flat ``ui/resourceUri`` key is sent too for hosts built on the early drafts.
    """
    ui: dict[str, Any] = {"resourceUri": resource_uri}
    if visibility is not None:
        ui["visibility"] = list(visibility)
    return {"ui": ui, "ui/resourceUri": resource_uri}


# ---------------------------------------------------------------------------
# Resources: resources/list + resources/read
# ---------------------------------------------------------------------------
#
# A resource is a document an MCP client can list and read (and a user can
# attach to a conversation), addressed by URI. Apps contribute them through a
# *provider*: an object that lists the resources a given user may see and reads
# one by URI. Providers decide access themselves, and existence-hide: a URI the
# user may not read is "not found", exactly like a generated tool's row.
#
# The MCP App views above are one built-in provider. ``apps.help`` registers the
# help pages as another (``smallstack://help/...``).


@dataclass
class Resource:
    """One resources/list entry."""

    uri: str
    name: str
    description: str = ""
    mime_type: str = "text/plain"
    title: str | None = None

    def as_rpc(self) -> dict[str, Any]:
        out: dict[str, Any] = {"uri": self.uri, "name": self.name, "mimeType": self.mime_type}
        if self.title:
            out["title"] = self.title
        if self.description:
            out["description"] = self.description
        return out


@dataclass
class ResourceContents:
    """One resources/read result."""

    uri: str
    text: str
    mime_type: str = "text/plain"
    meta: dict[str, Any] | None = None

    def as_rpc(self) -> dict[str, Any]:
        out: dict[str, Any] = {"uri": self.uri, "mimeType": self.mime_type, "text": self.text}
        if self.meta:
            out["_meta"] = self.meta
        return out


class ResourceProvider(Protocol):
    def list_resources(self, user: Any) -> Iterable[Resource]:
        """What ``user`` may see. Called per resources/list; keep it cheap."""
        ...

    def read_resource(self, uri: str, user: Any) -> ResourceContents | None:
        """The resource at ``uri``, or None when it is not this provider's or ``user`` may not read it."""
        ...


RESOURCE_PROVIDERS: dict[str, ResourceProvider] = {}


def register_resource_provider(name: str, provider: ResourceProvider) -> None:
    """Register (or replace) the provider called ``name``. Idempotent."""
    RESOURCE_PROVIDERS[name] = provider


class _UiResourceProvider:
    """The MCP App views registered with ``register_ui_resource``. Their pages
    are static shells (data arrives later through the host), so every
    authenticated user may list and read them."""

    def list_resources(self, user: Any) -> Iterable[Resource]:
        return [
            Resource(uri=r.uri, name=r.name, description=r.description, mime_type=MCP_APP_MIME_TYPE)
            for r in UI_RESOURCES.values()
        ]

    def read_resource(self, uri: str, user: Any) -> ResourceContents | None:
        r = UI_RESOURCES.get(uri)
        if r is None:
            return None
        return ResourceContents(
            uri=r.uri, text=r.render(), mime_type=MCP_APP_MIME_TYPE, meta={"ui": r.ui} if r.ui else None
        )


def resource_providers() -> list[ResourceProvider]:
    """The built-in MCP App provider first, then every registered one."""
    return [_UiResourceProvider(), *RESOURCE_PROVIDERS.values()]


# ---------------------------------------------------------------------------
# Per-request context (user + token visible to tool callbacks)
# ---------------------------------------------------------------------------


@dataclass
class ToolContext:
    user: Any  # AUTH_USER_MODEL instance
    token: Any  # APIToken instance
    # The HTTP request carrying the call, for tools that hand back absolute
    # links (an MCP App's "Open in SmallStack"). None outside the HTTP view.
    request: Any = None


_context_var: ContextVar[ToolContext | None] = ContextVar("mcp_tool_context", default=None)


def set_context(ctx: ToolContext | None) -> Any:
    """Set the current tool context. Returns a token usable with reset_context.

    Also makes the caller the writer of every row a tool saves
    (``apps.smallstack.scopes.writing_as``): what they may not see reads as
    missing, and a row adopts a scope only from what they can see (T2-7)."""
    from apps.smallstack.scopes import bind_writer

    return (_context_var.set(ctx), bind_writer(ctx.user) if ctx is not None else None)


def reset_context(token: Any) -> None:
    from apps.smallstack.scopes import unbind_writer

    ctx_token, writer_token = token
    if writer_token is not None:
        unbind_writer(writer_token)
    _context_var.reset(ctx_token)


def current_context() -> ToolContext:
    """Return the active ToolContext.

    Raises LookupError if called outside a tool dispatch — tool callbacks
    should rely on this; helpers shared across HTTP + tool paths must check
    `try: current_context() except LookupError`.
    """
    ctx = _context_var.get()
    if ctx is None:
        raise LookupError("ToolContext is not set. current_context() called outside a tool dispatch.")
    return ctx


def clear_registry_for_tests() -> None:
    """Test helper: wipe the registries between tests. Do not use in prod.

    This empties the *process-wide* registries that every app populated at
    startup. The project-root ``conftest.py`` snapshots both before every
    test and restores them afterwards (``isolated_tool_registry``), so a
    test that calls this cannot starve a later test of the startup tools —
    whatever order pytest runs the files in.
    """
    TOOL_REGISTRY.clear()
    TOOL_HANDLERS.clear()
    UI_RESOURCES.clear()
    RESOURCE_PROVIDERS.clear()


@contextmanager
def isolated_tool_registry() -> Iterator[None]:
    """Snapshot ``TOOL_REGISTRY`` / ``TOOL_HANDLERS`` and restore them on exit.

    The registries are module-level dicts filled during ``AppConfig.ready()``;
    nothing re-populates them later in the process. A test that wipes or
    mutates them must therefore put the startup state back, or every later
    test that asserts "my app's tools are registered" fails depending purely
    on file order. The root ``conftest.py`` applies this around every test.
    """
    tools = dict(TOOL_REGISTRY)
    handlers = dict(TOOL_HANDLERS)
    resources = dict(UI_RESOURCES)
    providers = dict(RESOURCE_PROVIDERS)
    try:
        yield
    finally:
        TOOL_REGISTRY.clear()
        TOOL_REGISTRY.update(tools)
        TOOL_HANDLERS.clear()
        TOOL_HANDLERS.update(handlers)
        UI_RESOURCES.clear()
        UI_RESOURCES.update(resources)
        RESOURCE_PROVIDERS.clear()
        RESOURCE_PROVIDERS.update(providers)
