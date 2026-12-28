"""The one ``Authorization`` header parser REST, MCP, view-as, feeds and the
dataset API share.

The auth scheme is case-insensitive (RFC 7235 §2.1): ``bearer``, ``Bearer``
and ``BEARER`` are one scheme. Every surface that reads the header asks this
module, so they can't disagree about which requests carry a token (G2-5).
"""

from __future__ import annotations

from typing import Any


def parse_authorization(header: str) -> tuple[str, str]:
    """``(scheme, credentials)`` of an ``Authorization`` header value: the
    scheme in lower case, the credentials stripped. ``("", "")`` for none."""
    scheme, _, credentials = (header or "").strip().partition(" ")
    return scheme.lower(), credentials.strip()


def request_authorization(request: Any) -> tuple[str, str]:
    """:func:`parse_authorization` of *request*'s ``Authorization`` header."""
    return parse_authorization(request.META.get("HTTP_AUTHORIZATION", ""))


def bearer_token(request: Any) -> str:
    """The credentials of a ``Bearer`` header, any case; ``""`` otherwise."""
    scheme, credentials = request_authorization(request)
    return credentials if scheme == "bearer" else ""


def has_bearer(request: Any) -> bool:
    """Whether *request* sends the ``Bearer`` scheme (with or without a token)."""
    return request_authorization(request)[0] == "bearer"


#: The schemes that carry an API token: ``Bearer <token>``, and ``Basic`` with
#: the token in the password (or user) slot for clients that can't set a header.
TOKEN_SCHEMES = ("bearer", "basic")


def carries_token(request: Any) -> bool:
    """Whether *request* sends a scheme that carries an API token (any case).
    REST answers such a request as the token's owner (or 401) and never falls
    back to the session, so view-as must treat it the same way (G4-1)."""
    return request_authorization(request)[0] in TOKEN_SCHEMES


#: The attribute that marks a view (a function, or a class-based view's class)
#: as an **API route**: it reads API tokens itself, answers as the token's owner
#: (never falling back to the session when a token scheme is sent) and answers
#: JSON. ``@api_view`` sets it, as do the CRUD REST views, the dashboards,
#: datasets and calendar JSON views and ``/mcp``. A JSON view of your own that
#: calls ``authenticate_api_request`` directly is marked with :func:`api_route`.
API_ROUTE_ATTR = "smallstack_api_route"


def api_route(view: Any) -> Any:
    """Mark *view* (a view function or a ``View`` subclass) as an API route
    (``API_ROUTE_ATTR``); returns it, so it works as a decorator."""
    setattr(view, API_ROUTE_ATTR, True)
    return view


def is_api_route(callback: Any) -> bool:
    """Whether a resolved view *callback* is marked as an API route (on the
    function, or on the class ``as_view()`` was called on)."""
    if getattr(callback, API_ROUTE_ATTR, False):
        return True
    return bool(getattr(getattr(callback, "view_class", None), API_ROUTE_ATTR, False))


def request_is_api_route(request: Any) -> bool:
    """Whether *request* goes to an API route: its resolved view when Django has
    resolved it, else the URLconf's answer for its path. ``False`` for a path
    no route matches."""
    match = getattr(request, "resolver_match", None)
    if match is None:
        from django.urls import Resolver404, resolve

        try:
            match = resolve(request.path_info, getattr(request, "urlconf", None))
        except Resolver404:
            return False
    return is_api_route(match.func)
