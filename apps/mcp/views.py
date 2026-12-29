"""JSON-RPC dispatcher for `/mcp` and `/mcp/`.

Both paths point at McpHttpView. This is deliberate: Django's APPEND_SLASH
301s POST → GET on /mcp, which breaks JSON-RPC silently. Claude.ai and
several other clients send POST /mcp (no trailing slash); we must accept it.

GET is a friendly JSON banner used by humans (and a couple of clients) to
sanity-check the server is reachable. POST is the JSON-RPC entry point.

The compat list in the spec is enforced here. Each bullet is a real
failure mode observed downstream — please don't "simplify" them away.
"""

from __future__ import annotations

import difflib
import inspect
import json
import logging
import time
from typing import Any

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import DataError
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.smallstack.logging import escape_control_chars
from apps.smallstack.nul_guard import find_nul

from .auth import authenticate, check_tool_access
from .oauth import absolute_url
from .server import (
    TOOL_HANDLERS,
    TOOL_REGISTRY,
    ToolContext,
    reset_context,
    resource_providers,
    set_context,
    tool_annotations,
    tool_error,
    tool_exists_for,
)

logger = logging.getLogger(__name__)

# -32xxx error codes per JSON-RPC 2.0
_RPC_PARSE_ERROR = -32700
_RPC_INVALID_REQUEST = -32600
#: Server-defined (-32000..-32099): the token is over its rate limit (a
#: resources/read; a tools/call refuses as a tool result, code rate_limited).
_RPC_RATE_LIMITED = -32029
_RPC_METHOD_NOT_FOUND = -32601
_RPC_INTERNAL_ERROR = -32603
_RPC_INVALID_PARAMS = -32602


def _truncate(value: str | bytes, limit: int = 256) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", errors="replace")
        except Exception:
            value = repr(value)
    if len(value) > limit:
        return value[:limit] + "…"
    return value


#: JSON-RPC bodies go without the spaces ``json.dumps`` puts after ``,`` and
#: ``:`` by default: nobody reads them by eye, and they were ~5% of tools/list (OPS27).
_COMPACT = {"separators": (",", ":")}


#: The refusal code (the vocabulary tool refusals and REST errors use) a
#: JSON-RPC error carries as ``error.data.code`` (OPS25): a client branches on
#: the same strings whichever way a failure reached it.
_RPC_REASONS: dict[int, str] = {
    _RPC_PARSE_ERROR: "invalid_argument",
    _RPC_INVALID_REQUEST: "invalid_argument",
    _RPC_INVALID_PARAMS: "invalid_argument",
    _RPC_METHOD_NOT_FOUND: "not_found",
    _RPC_INTERNAL_ERROR: "internal_error",
    _RPC_RATE_LIMITED: "rate_limited",
    -32002: "not_found",  # MCP: resource not found
}
_STATUS_REASONS = {401: "not_authenticated", 403: "not_permitted"}


def _rpc_error(rpc_id: Any, code: int, message: str, status: int = 200) -> JsonResponse:
    reason = _STATUS_REASONS.get(status) or _RPC_REASONS.get(code, "invalid_argument")
    error = {"code": code, "message": message, "data": {"code": reason, "message": message}}
    body = {"jsonrpc": "2.0", "id": rpc_id, "error": error}
    return JsonResponse(body, status=status, json_dumps_params=_COMPACT)


def _rpc_result(rpc_id: Any, result: Any, status: int = 200) -> JsonResponse:
    body = {"jsonrpc": "2.0", "id": rpc_id, "result": result}
    return JsonResponse(body, status=status, json_dumps_params=_COMPACT)


def _is_type(value: Any, kind: str) -> bool:
    """Whether *value* (decoded JSON) is a JSON Schema *kind*. An integer or a
    number may also come as a numeric string ("42"), which the tools convert
    and models often send; a string of anything else is refused."""
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        if isinstance(value, bool):
            return False
        if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
            return True
        return isinstance(value, str) and value.strip().lstrip("+-").isdigit()
    if kind == "number":
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return True
        try:
            float(value)
        except (TypeError, ValueError):
            return False
        return isinstance(value, str)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "null":
        return value is None
    return True  # a type this check doesn't know: the tool's to judge


def argument_type_problems(schema: dict[str, Any], args: dict[str, Any]) -> list[str]:
    """Each argument whose value isn't of its declared ``type`` in *schema*
    (``inputSchema``), as ``"name: expected integer, got string"``.

    A tool handed a number where it reads a string (``query.strip()``) raised,
    and the caller got a JSON-RPC -32603 naming the exception (G1-3); the
    dispatcher refuses these with ``invalid_argument`` before the tool runs.
    A ``null`` is let through as "not given", as the tools read it.
    """
    problems = []
    properties = schema.get("properties") or {}
    for name, value in args.items():
        declared = (properties.get(name) or {}).get("type") if isinstance(properties.get(name), dict) else None
        if declared is None or value is None:
            continue
        kinds = declared if isinstance(declared, list) else [declared]
        if not any(_is_type(value, kind) for kind in kinds):
            got = {bool: "boolean", int: "integer", float: "number", str: "string", list: "array", dict: "object"}
            problems.append(f"{name}: expected {' or '.join(kinds)}, got {got.get(type(value), type(value).__name__)}")
    return problems


def _one_refusal_shape(name: str, value: Any) -> Any:
    """A refusal ``{"error": "<sentence>", ...}`` as ``{"error": {"code", "message", ...}}``
    (OPS25): the one shape every tool refuses in, whoever wrote the tool. The
    other keys stay; a ``problems`` list is copied into the object."""
    if not (isinstance(value, dict) and isinstance(value.get("error"), str) and value["error"]):
        return value
    logger.warning("MCP tool %s refused with a bare string; use tool_error(code, message)", name)
    detail: dict[str, Any] = {"code": "invalid_argument", "message": value["error"]}
    if "problems" in value:
        detail["problems"] = value["problems"]
    return {**value, "error": detail}


def _rate_limited(rpc_id: Any, decision: Any, *, tool: bool) -> JsonResponse:
    """The one over-the-limit answer (G1-8): ``Retry-After`` on the response and
    ``{"code": "rate_limited", "message", "retry_after"}`` in the body, for a
    tool call and a resource read alike.

    Only the envelope differs, as MCP has it: a tool call's refusal is its
    result (HTTP 200, ``isError``), which a client hands to the model; a
    resource read has no result to refuse in, so it is HTTP 429 and JSON-RPC
    error -32029 with the same object as its ``data``.
    """
    refusal = {"code": "rate_limited", "message": decision.message, "retry_after": decision.retry_after}
    if tool:
        text = json.dumps({"error": refusal})
        response = _rpc_result(rpc_id, {"content": [{"type": "text", "text": text}], "isError": True})
    else:
        body = {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": _RPC_RATE_LIMITED, "message": decision.message}}
        body["error"]["data"] = refusal
        response = JsonResponse(body, status=429)
    response["Retry-After"] = str(decision.retry_after)
    return response


#: Reasons ``authenticate`` gives when the request carried no bearer token.
_NO_CREDENTIALS = frozenset({"missing_bearer", "empty_bearer"})


def _wwwauth_header(request: HttpRequest, auth_err: str | None = None) -> str:
    """RFC 9728 WWW-Authenticate header pointing the client at PRM metadata.

    ``error="invalid_token"`` only when a token was sent and refused: a request
    with no credentials gets no error code (RFC 6750 §3.1)."""
    prm_url = absolute_url(request, "/.well-known/oauth-protected-resource")
    error = "" if auth_err in _NO_CREDENTIALS else 'error="invalid_token", '
    return f'Bearer realm="mcp", {error}resource_metadata="{prm_url}"'


def _accepts_event_stream(accept: str) -> bool:
    """Whether an ``Accept`` header asks for ``text/event-stream``: that media
    type named exactly (case-insensitive, RFC 9110 §8.3.1), with a quality above
    zero (``q=0`` means "not acceptable", §12.4.2). ``*/*`` and ``text/*`` don't
    count: a browser or a plain GET gets the banner."""
    for media_range in accept.split(","):
        media_type, *params = (part.strip() for part in media_range.split(";"))
        if media_type.lower() != "text/event-stream":
            continue
        quality = 1.0
        for param in params:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
        if quality > 0:
            return True
    return False


def _negotiate_protocol_version(client_version: str | None) -> str:
    supported = list(getattr(settings, "MCP_SUPPORTED_PROTOCOL_VERSIONS", ["2025-06-18"]))
    if client_version and client_version in supported:
        return client_version
    return supported[0]


def _server_info() -> dict[str, Any]:
    return {
        "name": getattr(settings, "MCP_SERVER_NAME", "smallstack"),
        "version": getattr(settings, "MCP_SERVER_VERSION", "1.0.0"),
    }


def _list_resources(request: HttpRequest) -> list[dict[str, Any]]:
    """resources/list for whoever the bearer token says, or nobody.

    It never fails: some clients probe resources/list before (or without)
    authenticating and treat an error as "server broken" (the reason it was
    auth-free from the start). So no or a bad token gets an empty list, never a
    401, and a valid one gets what each provider lets that user see. A provider
    that raises is skipped, not allowed to take the list down.
    """
    user, token, auth_err = authenticate(request)
    if auth_err is not None or token is None or token.group_limited:
        return []  # a provider is told the user, and can't say which permission it needs
    ctx_token = set_context(ToolContext(user=user, token=token, request=request))
    try:
        out: list[dict[str, Any]] = []
        for provider in resource_providers():
            try:
                out.extend(r.as_rpc() for r in provider.list_resources(user))
            except Exception:
                logger.exception("MCP resource provider %r failed to list — skipping it", provider)
        return out
    finally:
        reset_context(ctx_token)


def _capabilities() -> dict[str, Any]:
    return {
        "tools": {"listChanged": False},
        "resources": {"listChanged": False},
        "prompts": {"listChanged": False},
    }


@method_decorator(csrf_exempt, name="dispatch")
class McpHttpView(View):
    """JSON-RPC over HTTP for MCP. Mounted at both /mcp and /mcp/."""

    #: An API route (authorization.API_ROUTE_ATTR): reads tokens itself, answers JSON.
    smallstack_api_route = True
    #: The body is checked here (a NUL in a tool argument is a tool refusal, in
    #: JSON-RPC), not by NulRefusalMiddleware (apps/smallstack/nul_guard.py).
    smallstack_checks_own_nul = True

    http_method_names = ["get", "post", "options"]

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        # A client opening the Streamable HTTP SSE channel (GET with Accept:
        # text/event-stream) must get a stream or 405 (MCP spec, transports):
        # this server answers every request on its POST, so 405, not the JSON
        # banner with a 200, which a client could take for a stream it can't read.
        if _accepts_event_stream(request.META.get("HTTP_ACCEPT", "")):
            resp = HttpResponse(status=405)
            resp["Allow"] = "POST, OPTIONS"
            return resp
        banner = {
            **_server_info(),
            "transport": "http+json-rpc",
            "supported_protocol_versions": list(
                getattr(settings, "MCP_SUPPORTED_PROTOCOL_VERSIONS", [])
            ),
            "endpoints": {
                "rpc": absolute_url(request, "/mcp"),
                "oauth_authorization_server": absolute_url(
                    request, "/.well-known/oauth-authorization-server"
                ),
                "oauth_protected_resource": absolute_url(
                    request, "/.well-known/oauth-protected-resource"
                ),
            },
            "docs": "/smallstack/help/smallstack/mcp/",
        }
        return JsonResponse(banner)

    def options(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        resp = HttpResponse(status=204)
        resp["Allow"] = "GET, POST, OPTIONS"
        return resp

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        started = time.perf_counter()
        ua = _truncate(request.META.get("HTTP_USER_AGENT", ""))
        accept = _truncate(request.META.get("HTTP_ACCEPT", ""))
        has_auth = bool(request.META.get("HTTP_AUTHORIZATION"))
        body_bytes = request.body or b""
        logger.info(
            "MCP REQ ua=%s accept=%s has_auth=%s body_len=%d",
            ua, accept, has_auth, len(body_bytes),
        )

        # Parse JSON body
        try:
            payload = json.loads(body_bytes or b"{}")
        except (json.JSONDecodeError, ValueError):
            logger.warning("MCP REQ parse_error body=%s", _truncate(body_bytes))
            return _rpc_error(None, _RPC_PARSE_ERROR, "Parse error", status=400)

        # A syntactically valid but non-object body (array/string/number/null,
        # e.g. a JSON-RPC batch) must yield -32600 Invalid Request, not an
        # uncaught AttributeError → HTTP 500. This runs pre-auth, so it also
        # closes a trivial unauthenticated way to spam 500s.
        if not isinstance(payload, dict):
            logger.warning("MCP REQ invalid_request: non-object body")
            return _rpc_error(
                None, _RPC_INVALID_REQUEST, "Invalid Request: body must be a JSON object", status=400
            )

        method = payload.get("method", "")
        rpc_id = payload.get("id")
        params = payload.get("params") or {}
        if not isinstance(params, dict):
            return _rpc_error(
                rpc_id, _RPC_INVALID_REQUEST, "Invalid Request: params must be an object", status=400
            )
        logger.info("MCP REQ method=%s id=%s params_keys=%s", method, rpc_id, list(params.keys()))

        # A NUL character can't reach the database (Postgres refuses it, and the
        # caller got -32603 naming the DataError: evaluation 56, P1-2). A tool
        # call is refused as a tool result (below, invalid_argument); any other
        # method's params as invalid params.
        if method != "tools/call" and find_nul(params) is not None:
            return _rpc_error(
                rpc_id, _RPC_INVALID_PARAMS, "Invalid params: a value contains a NUL character (\\x00)", status=400
            )

        response: HttpResponse | None = None
        try:
            # notifications/* — must return 202 + EMPTY body. Don't authenticate
            # them; some clients send notifications/initialized before any auth.
            if method.startswith("notifications/"):
                response = HttpResponse(status=202)
                return response

            # initialize asks for sign-in up front: every tool needs a token, and
            # clients (Claude Desktop's "Add custom connector") probe with an
            # unauthenticated initialize to decide whether the server needs
            # sign-in at all. A 200 here reads as "No sign-in" and the connector
            # then fails on the first tools/list. MCP_INITIALIZE_REQUIRES_AUTH =
            # False restores the old auth-free handshake.
            if method == "initialize":
                if getattr(settings, "MCP_INITIALIZE_REQUIRES_AUTH", True):
                    _, _, auth_err = authenticate(request)
                    if auth_err is not None:
                        response = _rpc_error(
                            rpc_id, _RPC_INVALID_REQUEST, f"Unauthorized: {auth_err}", status=401
                        )
                        response["WWW-Authenticate"] = _wwwauth_header(request, auth_err)
                        logger.info("MCP AUTH initialize needs sign-in reason=%s", auth_err)
                        return response
                client_version = (params.get("protocolVersion") or "").strip() or None
                negotiated = _negotiate_protocol_version(client_version)
                result = {
                    "protocolVersion": negotiated,
                    "serverInfo": _server_info(),
                    "capabilities": _capabilities(),
                }
                response = _rpc_result(rpc_id, result)
                return response

            # ping is auth-free
            if method == "ping":
                response = _rpc_result(rpc_id, {})
                return response

            # Capability probes — return empty success rather than -32601.
            # resources/list never fails (see _list_resources): an anonymous
            # probe gets [], a valid token gets what that user may read.
            if method == "resources/list":
                response = _rpc_result(rpc_id, {"resources": _list_resources(request)})
                return response
            if method == "resources/templates/list":
                response = _rpc_result(rpc_id, {"resourceTemplates": []})
                return response
            if method == "prompts/list":
                response = _rpc_result(rpc_id, {"prompts": []})
                return response
        finally:
            if response is not None:
                duration = (time.perf_counter() - started) * 1000
                logger.info(
                    "MCP RESP method=%s status=%d duration_ms=%.2f",
                    method, response.status_code, duration,
                )

        # Everything below requires authentication.
        user, token, auth_err = authenticate(request)
        if auth_err is not None:
            resp = _rpc_error(rpc_id, _RPC_INVALID_REQUEST, f"Unauthorized: {auth_err}", status=401)
            resp["WWW-Authenticate"] = _wwwauth_header(request, auth_err)
            logger.warning("MCP AUTH failed method=%s reason=%s", method, auth_err)
            return resp

        # auth_err is None ⇒ authenticate() returned a bound token/user pair.
        assert token is not None

        # Bind a per-request ToolContext for any tool callback.
        ctx_token = set_context(ToolContext(user=user, token=token, request=request))
        try:
            if method == "resources/read":
                # Counted as a read against the token's rate limit, like a read tool.
                from apps.smallstack import rate_limits

                decision = rate_limits.hit(token, write=False)
                rate_limits.remember(request, decision)
                if not decision.allowed:
                    logger.warning("MCP RESOURCE rate_limited token=%s", getattr(token, "pk", None))
                    return _rate_limited(rpc_id, decision, tool=False)
                uri = str(params.get("uri") or "")
                # A group-limited token reads none: see _list_resources.
                for provider in [] if token.group_limited else resource_providers():
                    try:
                        found = provider.read_resource(uri, user)
                    except Exception as exc:
                        logger.exception("MCP resource provider %r failed to read %s", provider, uri)
                        message = f"Reading {uri} failed: {exc.__class__.__name__}"
                        return _rpc_error(rpc_id, _RPC_INTERNAL_ERROR, message)
                    if found is not None:
                        return _rpc_result(rpc_id, {"contents": [found.as_rpc()]})
                # -32002 is MCP's "resource not found". Also the answer for a
                # resource this user may not read: providers existence-hide.
                return _rpc_error(rpc_id, -32002, f"Resource not found: {uri}")

            if method == "tools/list":
                # Round-2 surfaces audit §3.3 follow-up + quality review:
                # filter tools/list so the caller only sees tools their
                # token is actually allowed to invoke. Two checks:
                #
                # 1. check_tool_access — same gate used at call time, plus
                #    write-tool blocking for readonly tokens. Covers most
                #    cases.
                # 2. td.visible_to(user) — opt-in callable a tool can set
                #    when its gate isn't expressible as a flat
                #    ``requires_access`` level. The search MCP tools use
                #    this to honour the underlying view's ``search_access``
                #    tier, which check_tool_access can't see (round-2 audit
                #    §3.3 follow-up: search_users was visible-but-non-
                #    functional to non-staff callers in v0.11.10).
                tools = []
                for td in TOOL_REGISTRY.values():
                    if not tool_exists_for(td, user):
                        continue
                    if check_tool_access(token, td, mixins=None) is not None:
                        continue
                    if td.visible_to is not None:
                        try:
                            if not td.visible_to(user):
                                continue
                        except Exception:
                            # A misconfigured visible_to callback fails
                            # SAFE: hide the tool rather than expose it.
                            logger.exception(
                                "MCP tool %r visible_to callback raised — hiding from list",
                                td.name,
                            )
                            continue
                    entry: dict[str, Any] = {
                        "name": td.name,
                        "description": td.description,
                        "inputSchema": td.input_schema,
                    }
                    if td.output_schema:
                        entry["outputSchema"] = td.output_schema
                    entry["annotations"] = tool_annotations(td)
                    if td.meta:
                        entry["_meta"] = td.meta
                    tools.append(entry)
                return _rpc_result(rpc_id, {"tools": tools})

            if method == "tools/call":
                name = (params.get("name") or "").strip()
                tool_args = params.get("arguments") or {}
                tdef = TOOL_REGISTRY.get(name)
                if tdef is not None and not tool_exists_for(tdef, user):
                    tdef = None  # absent for this caller: answered as a name nobody registered
                if tdef is None:
                    # Suggest only tools that exist for this caller: a scoped
                    # dataset's tool name would say what another scope has (T2-1).
                    names = [n for n, td in TOOL_REGISTRY.items() if tool_exists_for(td, user)]
                    close = difflib.get_close_matches(str(name), names, n=3)
                    hint = f"; did you mean {', '.join(close)}?" if close else "; tools/list has them all"
                    return _rpc_error(rpc_id, _RPC_METHOD_NOT_FOUND, f"Unknown tool: {name}{hint}")

                # Tool-level access check
                deny = check_tool_access(token, tdef, mixins=None)
                if deny:
                    logger.warning("MCP TOOL deny tool=%s reason=%s", name, deny)
                    return _rpc_error(rpc_id, _RPC_INVALID_REQUEST, f"Forbidden: {deny}", status=403)

                handler = TOOL_HANDLERS.get(name)
                if handler is None:
                    return _rpc_error(rpc_id, _RPC_INTERNAL_ERROR, f"Tool {name} has no handler")

                def _refuse(code: str, message: str) -> JsonResponse:
                    refusal = {"error": {"code": code, "message": message}}
                    return _rpc_result(
                        rpc_id, {"content": [{"type": "text", "text": json.dumps(refusal)}], "isError": True}
                    )

                if not isinstance(tool_args, dict):
                    return _refuse("invalid_argument", "arguments must be an object of named arguments")

                # The schema says additionalProperties: false, so hold callers to it.
                # Dropping a misspelt argument and reporting success is the worst
                # answer a model can get: it believes the edit landed.
                schema = tdef.input_schema or {}
                if schema.get("additionalProperties") is False:
                    accepted = schema.get("properties") or {}
                    unknown = sorted(k for k in tool_args if k not in accepted)
                    if unknown:
                        message = f"unknown argument(s) {unknown}; this tool accepts {sorted(accepted)}"
                        try:
                            hint = tdef.unknown_argument_hint(unknown) if tdef.unknown_argument_hint else ""
                        except Exception:  # noqa: BLE001 — advice is optional; the refusal stands
                            hint = ""
                        if hint:
                            message = f"{message}. {hint}"
                        return _refuse("invalid_argument", message)
                wrong = argument_type_problems(schema, tool_args)
                if wrong:
                    return _refuse("invalid_argument", "; ".join(wrong))
                nul_at = find_nul(tool_args)
                if nul_at is not None:
                    where = f"argument {escape_control_chars(nul_at)!r}" if nul_at else "an argument"
                    return _refuse(
                        "invalid_argument", f"{where} contains a NUL character (\\x00), which can't be stored"
                    )

                # The token's rate limit (apps/smallstack/rate_limits.py): refused
                # before the tool runs, in the one refusal shape.
                from apps.smallstack import rate_limits

                decision = rate_limits.hit(token, write=bool(tdef.write))
                rate_limits.remember(request, decision)
                if not decision.allowed:
                    logger.warning("MCP TOOL rate_limited tool=%s token=%s", name, getattr(token, "pk", None))
                    return _rate_limited(rpc_id, decision, tool=True)

                tool_started = time.perf_counter()
                try:
                    if inspect.iscoroutinefunction(handler):
                        # async_to_sync, NOT asyncio.run. The difference is where
                        # a handler's sync_to_async(thread_sensitive=True) — the
                        # default, and what every tool uses for ORM work — runs:
                        # async_to_sync installs a CurrentThreadExecutor, so the
                        # ORM code executes on THIS thread, on this request's
                        # connection, inside its transaction. asyncio.run has no
                        # such context, so asgiref routed every tool's DB work to
                        # its process-global single_thread_executor — one shared
                        # background thread with its own long-lived connection:
                        # outside the request's transaction in production,
                        # serialized process-wide, prone to killing Postgres
                        # test teardowns ("cursor already closed" flushes), and
                        # one nested thread-sensitive call away from asgiref's
                        # "would deadlock" guard. SQLite's shared in-memory
                        # connection masked all of it.
                        result_value = async_to_sync(handler)(tool_args)
                    else:
                        result_value = handler(tool_args)
                except (Http404, ObjectDoesNotExist, PermissionDenied) as exc:
                    # A lookup or a permission check the tool didn't turn into a
                    # refusal itself: the one refusal shape an agent branches on,
                    # not a -32603 naming the exception class (T3-4).
                    logger.warning("MCP TOOL unhandled refusal tool=%s exc=%s", name, exc.__class__.__name__)
                    if isinstance(exc, PermissionDenied):
                        result_value = tool_error("not_permitted", str(exc) or "You can't do that.")
                    else:
                        result_value = tool_error("not_found", str(exc) or "Not found.")
                except ValidationError as exc:
                    # A value of the right type the database can't take (a post
                    # id that isn't a UUID): the caller's to fix (G1-3).
                    logger.warning("MCP TOOL unhandled validation tool=%s", name)
                    # A model's field errors (apps.smallstack.storable: too long,
                    # a NUL) name the field (evaluation 56, P1-5).
                    if hasattr(exc, "error_dict"):
                        parts = [f"{field}: {' '.join(msgs)}" for field, msgs in exc.message_dict.items()]
                    else:
                        parts = list(exc.messages)
                    result_value = tool_error("invalid_argument", "; ".join(parts))
                except DataError:
                    # A value the database refused (longer than its column, or
                    # one it can't store) that the tool didn't check: the
                    # caller's to fix, and the database's message stays in the
                    # log (evaluation 56, P1-2, P1-5).
                    logger.exception("MCP TOOL database refused a value tool=%s", name)
                    result_value = tool_error(
                        "invalid_argument",
                        "A value was refused by the database (too long, or a character it can't store); "
                        "check the argument lengths in this tool's inputSchema.",
                    )
                except ValueError as exc:
                    # An argument the tool couldn't use (a word where it looks up
                    # an id, an unknown mode): logged with its traceback.
                    logger.exception("MCP TOOL value error tool=%s", name)
                    message = escape_control_chars(str(exc))[:300] or "Invalid argument."
                    result_value = tool_error("invalid_argument", message)
                except Exception as exc:
                    # Never the exception's text: it can carry SQL, a database
                    # message or a value. The log has it, under the request id.
                    logger.exception("MCP TOOL exception tool=%s", name)
                    request_id = getattr(request, "id", "")
                    return _rpc_error(
                        rpc_id,
                        _RPC_INTERNAL_ERROR,
                        f"Tool {name} failed with an internal error ({exc.__class__.__name__})"
                        + (f"; request id {request_id}" if request_id else ""),
                    )
                duration = (time.perf_counter() - tool_started) * 1000
                result_value = _one_refusal_shape(name, result_value)
                # Wrap the value in TextContent for MCP clients
                text = json.dumps(result_value, default=str)
                # A tool that refuses (not eligible, conflict, not found) returns
                # a top-level "error" key by convention. Reporting that as
                # isError:false made a refusal indistinguishable from success at
                # the protocol level — a model checking isError would read
                # "approval refused" as "approved". For an approvals gate that is
                # the one failure you cannot have. Truthy, not "in": a
                # success that reports ``"error": null`` (metric_value's shape) is
                # still a success.
                is_error = isinstance(result_value, dict) and bool(result_value.get("error"))
                logger.info(
                    "MCP TOOL tool=%s user_pk=%s duration_ms=%.2f result_len=%d is_error=%s",
                    name, getattr(user, "pk", None), duration, len(text), is_error,
                )
                call_result: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
                # The same value as structured JSON (MCP 2025-06-18), so a client
                # or an MCP App view reads fields instead of re-parsing the text.
                # The text block stays: it is what older clients and the model see.
                # A refusal from a tool that declares an outputSchema goes as text
                # only: the TypeScript SDK validates structuredContent against the
                # (success) schema even when isError is set, and would throw.
                if isinstance(result_value, dict) and not (is_error and tdef.output_schema):
                    call_result["structuredContent"] = json.loads(text)
                return _rpc_result(rpc_id, call_result)

            # Unknown method
            return _rpc_error(rpc_id, _RPC_METHOD_NOT_FOUND, f"Method not found: {method}")
        finally:
            reset_context(ctx_token)
            duration = (time.perf_counter() - started) * 1000
            logger.info("MCP RESP method=%s duration_ms=%.2f", method, duration)


