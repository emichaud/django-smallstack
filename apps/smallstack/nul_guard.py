"""Refuse a NUL character at the boundary, before anything reaches the database.

PostgreSQL can't store ``\\x00`` in a text, varchar or jsonb value: a query or a
write that carries one raises ``DataError``. SQLite stores it, so on SQLite a
NUL in a search box, a filter, a lookup or a JSON field went through quietly and
on Postgres the same request answered 500, or an MCP ``-32603`` naming the
database error (evaluation 56, P1-1 … P1-4). No legitimate value holds one: a
form already refuses it ("Null characters are not allowed"), but search and
filter parameters, MCP arguments, JSON fields and service-layer writes skip
forms.

So it is refused once, where values come in:

- :class:`NulRefusalMiddleware`, for HTTP: a NUL in the path, a query parameter
  (name or value), a form field, or any string of a JSON body (a key or a
  value, including JSON nested in a string, such as a ``headers`` textarea) is
  answered 400 before the view runs: the JSON error envelope
  (``{"error": {"code": "invalid_argument", …}}``) on an API route, the 400
  page otherwise. Login, axes' lockout lookup and the token endpoint never see
  it (P1-3). A cookie holding one is dropped, so the session lookup can't
  either. A view that refuses a NUL itself, in its protocol's error shape (the
  MCP endpoint in JSON-RPC, the OAuth endpoints in RFC 6749's), sets
  :data:`CHECKS_OWN_NUL_ATTR`.
- :func:`find_nul`, for the MCP dispatcher: a tool argument holding one is
  refused with ``invalid_argument``.

File uploads are not checked (a file's bytes may be anything).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from django.http import HttpRequest, HttpResponse

NUL = "\x00"

#: Set on a view (function, or the class ``as_view()`` was called on) that
#: refuses a NUL in its own query and body, in its protocol's error shape (the
#: MCP endpoint in JSON-RPC, the OAuth endpoints in RFC 6749's); the
#: middleware still checks the path.
CHECKS_OWN_NUL_ATTR = "smallstack_checks_own_nul"

#: A JSON escape for NUL (``\u0000``), in text that may be JSON.
_ESCAPED_NUL = re.compile(r"\\u0000", re.IGNORECASE)
_ESCAPED_NUL_BYTES = re.compile(rb"\\u0000", re.IGNORECASE)

_FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


def _embedded_json_has_nul(text: str) -> bool:
    """Whether *text* is JSON (an object, array or string) that decodes to a NUL:
    a JSON field sent as text, as a form's textarea or a REST string does."""
    if not _ESCAPED_NUL.search(text):
        return False
    stripped = text.strip()
    if not stripped or stripped[0] not in '{["':
        return False
    try:
        decoded = json.loads(stripped)
    except (ValueError, RecursionError):
        return False
    return find_nul(decoded) is not None


def find_nul(value: Any, where: str = "") -> str | None:
    """Where in *value* (a JSON-like value: str, list, dict, scalars) a NUL is,
    as a dotted path (``""`` for *value* itself, ``"headers.X"``, ``"items[2]"``),
    or ``None`` when there is none. Keys are checked as well as values, and a
    string holding JSON is looked into."""
    if isinstance(value, str):
        if NUL in value or _embedded_json_has_nul(value):
            return where
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            label = f"{where}.{key}" if where else str(key)
            if isinstance(key, str) and NUL in key:
                return (where or "") + "[key]"
            found = find_nul(item, label)
            if found is not None:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = find_nul(item, f"{where}[{index}]")
            if found is not None:
                return found
        return None
    return None


def _label(name: str) -> str:
    """A field name fit to quote back: its NULs (and other controls) escaped."""
    from .logging import escape_control_chars

    return escape_control_chars(name)[:80]


def _in_querydict(data: Any, kind: str) -> str | None:
    for key, values in data.lists():
        if NUL in key:
            return f"a {kind} name"
        for value in values:
            if isinstance(value, str) and (NUL in value or _embedded_json_has_nul(value)):
                return f"{kind} {_label(key)!r}"
    return None


def _in_body(request: HttpRequest) -> str | None:
    """Where the request body carries a NUL, or ``None``. Reads only bodies the
    view would read anyway: a form (``request.POST``, or parsed here for a PUT
    or PATCH) and JSON."""
    from django.core.exceptions import RequestDataTooBig, TooManyFieldsSent
    from django.http.request import RawPostDataException

    content_type = (request.content_type or "").lower()
    try:
        if content_type.startswith(_FORM_TYPES):
            if request.method == "POST":
                # Read the body first when it fits in memory, so the form is
                # parsed from the cached bytes and a view that reads
                # ``request.body`` afterwards still can. A large upload is
                # parsed from the stream, as the view itself would.
                from django.conf import settings

                limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
                try:
                    length = int(request.META.get("CONTENT_LENGTH") or 0)
                except ValueError:
                    length = 0
                if limit is None or length <= limit:
                    request.body  # noqa: B018 — caches the body
                return _in_querydict(request.POST, "form field")
            if content_type.startswith("application/x-www-form-urlencoded"):
                from django.http import QueryDict

                return _in_querydict(QueryDict(request.body, encoding=request.encoding), "form field")
            import io

            from django.http.multipartparser import MultiPartParser

            data, _files = MultiPartParser(request.META, io.BytesIO(request.body), request.upload_handlers).parse()
            return _in_querydict(data, "form field")
        if "json" in content_type or (not content_type and request.method not in ("GET", "HEAD", "OPTIONS")):
            body = request.body
            if not body or not (b"\x00" in body or _ESCAPED_NUL_BYTES.search(body)):
                return None
            if b"\x00" in body:
                return "the request body"
            try:
                payload = json.loads(body)
            except (ValueError, RecursionError):
                return None  # not JSON: the view answers that
            found = find_nul(payload)
            if found is None:
                return None
            return f"JSON value {_label(found)!r}" if found else "the JSON body"
    except (RequestDataTooBig, TooManyFieldsSent, RawPostDataException):
        return None  # the view meets the same and answers it
    except Exception:  # noqa: BLE001 — a body the view can't parse either; its answer stands
        return None
    return None


def find_nul_in_request(request: HttpRequest, *, values: bool = True) -> str | None:
    """Where *request* carries a NUL (``"the path"``, ``"query parameter 'q'"``,
    ``"form field 'name'"``, ``"JSON value 'headers.X'"``), or ``None``."""
    if NUL in request.path or NUL in request.path_info:
        return "the path"
    if not values:
        return None
    return _in_querydict(request.GET, "query parameter") or _in_body(request)


def checks_own_nul(view: Any) -> Any:
    """Mark *view* (a function, or a ``View`` subclass) as refusing a NUL in its
    own query and body (:data:`CHECKS_OWN_NUL_ATTR`); returns it, so it works
    as the outermost decorator."""
    setattr(view, CHECKS_OWN_NUL_ATTR, True)
    return view


def _checks_own_values(view_func: Any) -> bool:
    if getattr(view_func, CHECKS_OWN_NUL_ATTR, False):
        return True
    return bool(getattr(getattr(view_func, "view_class", None), CHECKS_OWN_NUL_ATTR, False))


def refusal(request: HttpRequest, where: str, *, api: bool) -> HttpResponse:
    """The 400 for a NUL in *where*: the error envelope for an API caller, the
    400 page for a browser."""
    message = f"{where[0].upper()}{where[1:]} contains a NUL character (\\x00), which can't be stored."
    if api:
        from django.http import JsonResponse

        from .error_envelope import envelope

        return JsonResponse(envelope({"error": message, "code": "invalid_argument"}, 400), status=400)
    from django.core.exceptions import BadRequest
    from django.urls import get_resolver

    handler: Any = get_resolver(getattr(request, "urlconf", None)).resolve_error_handler(400)
    response: HttpResponse = handler(request, BadRequest(message))
    return response


def _wants_api_answer(request: HttpRequest, view_func: Any) -> bool:
    from .authorization import is_api_route
    from .error_envelope import _is_api_path, _wants_json

    return is_api_route(view_func) or _is_api_path(request.path) or _wants_json(request)


class NulRefusalMiddleware:
    """Answer 400 to a request that carries a NUL anywhere a view would read it
    (see the module doc). The check runs in ``process_view``, after the URL is
    resolved and every middleware's request phase, so the refusal is still
    logged by the request log; the cookie scrub runs first, before the session
    is loaded."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        cookies = request.COOKIES
        for name in [k for k, v in cookies.items() if NUL in k or NUL in v]:
            del cookies[name]
        return self.get_response(request)

    def process_view(
        self, request: HttpRequest, view_func: Any, view_args: Any, view_kwargs: Any
    ) -> HttpResponse | None:
        where = find_nul_in_request(request, values=not _checks_own_values(view_func))
        if where is None:
            return None
        import logging

        logging.getLogger(__name__).warning(
            "Refused a request with a NUL character in %s: %s %s",
            where,
            request.method,
            request.resolver_match.route if request.resolver_match else "",
        )
        return refusal(request, where, api=_wants_api_answer(request, view_func))
