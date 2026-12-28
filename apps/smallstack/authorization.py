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
