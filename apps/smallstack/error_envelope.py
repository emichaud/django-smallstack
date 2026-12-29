"""One error envelope for every JSON failure (OPS25).

An agent working SmallStack over REST met three error shapes and over MCP
three more: ``{"errors": {"__all__": [...]}}`` from the CRUD API and the auth
endpoints, ``{"errors": {"<field>": [...]}}`` for a bad form, ``{"error":
"<sentence>", "problems"?: [...]}`` from the dashboards, datasets, calendar,
runbook and webhooks routes, and on MCP ``{"error": {"code", "message"}}`` tool
refusals next to ``{"error": "<sentence>"}`` ones and bare JSON-RPC errors.
Each self-corrected; every client had to handle them all.

Now every JSON error response (status 400 and up) carries::

    {"error": {"code": "<slug>", "message": "<sentence>", ...detail}}

``code`` is from the closed vocabulary MCP refusals already used
(``invalid_argument``, ``validation_error``, ``not_authenticated``,
``not_permitted``, ``not_found``, ``method_not_allowed``, ``conflict``,
``rate_limited``, ``unsupported``, ``internal_error``; a route's own ``code``
wins). A bad form adds ``fields`` (``{"<field>": ["<message>", …]}``); a
``problems`` list, ``retry_after`` or ``retry_after_seconds`` is copied in.

**Old keys stay for a release.** ``errors`` (the ``{"__all__": [...]}`` /
field dict) and a top-level ``code`` are kept where a response had them, and
added to the responses that had only ``error``. The one break: a body whose
``error`` was a string now has the object there — read ``error.message``
(UPGRADING.md has the one-line shim).

``ErrorEnvelopeMiddleware`` applies it to every JSON error response, so a route
added tomorrow answers in it too; ``envelope()`` is the function, for code
that builds a body itself. Left alone: the MCP JSON-RPC endpoint (JSON-RPC's
own ``{"error": {"code": <int>, "message", "data"}}``, whose ``data`` carries
the same object) and OAuth's RFC 6749 ``{"error", "error_description"}``.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from django.http import HttpRequest, HttpResponse

#: The code a status means when the route gave none.
STATUS_CODES: dict[int, str] = {
    400: "invalid_argument",
    401: "not_authenticated",
    403: "not_permitted",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    410: "not_found",
    412: "conflict",
    413: "invalid_argument",
    415: "invalid_argument",
    422: "validation_error",
    429: "rate_limited",
}

#: Detail keys copied from the body into the error object.
_DETAIL_KEYS = ("problems", "retry_after", "retry_after_seconds")


def code_for(status: int) -> str:
    if status in STATUS_CODES:
        return STATUS_CODES[status]
    return "internal_error" if status >= 500 else "invalid_argument"


def _messages(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(v.get("message", v)) if isinstance(v, dict) else str(v) for v in value]
    return [str(value)]


def envelope(payload: dict[str, Any], status: int) -> dict[str, Any]:
    """*payload* with ``error: {code, message, …}`` added; every key it had is kept,
    except a string ``error``, which becomes the object's ``message``."""
    current = payload.get("error")
    if isinstance(current, dict) and "message" in current:
        if "code" in current:
            return payload
        return {**payload, "error": {"code": payload.get("code") or code_for(status), **current}}

    out = dict(payload)
    detail: dict[str, Any] = {}
    errors = payload.get("errors")
    fields: dict[str, list[str]] = {}
    if isinstance(current, str) and current:
        message = current
        out.setdefault("errors", {"__all__": [message]})
    elif isinstance(errors, dict) and errors:
        general = _messages(errors.get("__all__", [])) if "__all__" in errors else []
        fields = {str(k): _messages(v) for k, v in errors.items() if k != "__all__"}
        parts = general + [f"{k}: {' '.join(v)}" for k, v in fields.items()]
        message = "; ".join(p for p in parts if p) or "The request was refused."
    elif isinstance(errors, (list, tuple)) and errors:
        message = "; ".join(_messages(errors))
    else:
        message = str(payload.get("detail") or payload.get("message") or "") or _reason(status)
        out.setdefault("errors", {"__all__": [message]})
    code = payload.get("code") if isinstance(payload.get("code"), str) else None
    if not code:
        code = "validation_error" if fields and status in (400, 422) else code_for(status)
    if fields:
        detail["fields"] = fields
    for key in _DETAIL_KEYS:
        if key in payload:
            detail[key] = payload[key]
    out["error"] = {"code": code, "message": message, **detail}
    return out


def _reason(status: int) -> str:
    from http import HTTPStatus

    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


#: Paths whose error bodies follow another standard (JSON-RPC, RFC 6749).
_EXCLUDED_PREFIXES = ("/mcp", "/.well-known/")


def _wants_json(request: HttpRequest) -> bool:
    """A client of the API rather than a browser: it sent a token, or asked for JSON only."""
    if request.META.get("HTTP_AUTHORIZATION"):
        return True
    accept = request.META.get("HTTP_ACCEPT", "")
    return "application/json" in accept and "text/html" not in accept


def _is_api_path(path: str) -> bool:
    return path.startswith("/api/") or "/api/" in path


class ErrorEnvelopeMiddleware:
    """Put every JSON error response in the one envelope (see the module doc).

    Also answers an API client (a token, or ``Accept: application/json``) on an
    API route (``authorization.api_route``) or an ``…/api/…`` path with the
    envelope where Django would have sent an HTML 404 page or an empty 405 (a
    method the route doesn't take, an unknown key).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        status = response.status_code
        if status < 400 or getattr(response, "streaming", False):
            return response
        if request.path.startswith(_EXCLUDED_PREFIXES):
            return response
        content_type = response.get("Content-Type", "")
        if "json" in content_type:
            return self._rewrite_json(response, status)
        if status in (404, 405) and _wants_json(request):
            # A route that declares itself an API route (authorization.api_route:
            # the datasets JSON routes have no /api/ in their path, H1-5), or any
            # …/api/… path, a route or not.
            from .authorization import request_is_api_route

            resolved = getattr(request, "resolver_match", None) is not None
            if (resolved and request_is_api_route(request)) or _is_api_path(request.path):
                return self._replace(response, status, routed=resolved)
        return response

    @staticmethod
    def _rewrite_json(response: HttpResponse, status: int) -> HttpResponse:
        if response.get("Content-Encoding"):
            return response  # already compressed by the route itself: leave it
        try:
            payload = json.loads(response.content or b"null")
        except (ValueError, UnicodeDecodeError):
            return response
        if not isinstance(payload, dict) or "jsonrpc" in payload or "error_description" in payload:
            return response
        rewritten = envelope(payload, status)
        if rewritten is payload:
            return response
        response.content = json.dumps(rewritten, ensure_ascii=False).encode("utf-8")
        if response.has_header("Content-Length"):
            response["Content-Length"] = str(len(response.content))
        return response

    @staticmethod
    def _replace(response: HttpResponse, status: int, *, routed: bool = False) -> HttpResponse:
        from django.http import JsonResponse

        # A route's own 404 (an unknown key, an unknown blog) is "Not found.";
        # only a path no route matches is "no API route here" (evaluation 56
        # H3-5: the public blog API, which reads no tokens and so isn't an
        # API route, said "no API route here" for an unknown blog).
        not_found = "Not found." if routed else "Not found: no API route here."
        message = {404: not_found, 405: "Method not allowed."}[status]
        replacement = JsonResponse(envelope({"errors": {"__all__": [message]}}, status), status=status)
        for header in ("Allow", "X-Request-ID", "Retry-After"):
            if response.has_header(header):
                replacement[header] = response[header]
        return replacement
