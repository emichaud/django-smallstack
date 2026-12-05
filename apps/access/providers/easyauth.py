"""Principal reader for Azure App Service / Container Apps authentication
("Easy Auth") in front of Microsoft Entra. A preset for
:class:`~apps.access.providers.proxy.TrustedProxyMiddleware`::

    SMALLSTACK_DIRECTORY_PRINCIPAL_READER = "apps.access.providers.easyauth.read_principal"

Easy Auth forwards who the person is in headers it strips from what a client
sends:

- ``X-MS-CLIENT-PRINCIPAL``: base64 JSON, ``{"auth_typ": "aad", "role_typ":
  "<the claim type roles use>", "claims": [{"typ": ..., "val": ...}, ...]}``,
  one entry per value (several ``roles`` entries for several roles);
- ``X-MS-CLIENT-PRINCIPAL-ID``: the user's object id (``oid``), the subject;
- ``X-MS-CLIENT-PRINCIPAL-IDP``: the identity provider, ``aad`` for Entra.

Trust, the 403s, the cache and the sign-in are the middleware's; this module
only reads.

**Roles.** Entra sends app roles in the ``roles`` claim (v2 tokens), or under
the ``…/claims/role`` URI (v1), and Easy Auth names the type it used in
``role_typ``; all three are read. No role claim at all is ``None``, never
``[]``: the sync then changes nothing and the middleware refuses. Entra leaves
the claim out when the person holds no role, so removing someone from every
role refuses them at once but leaves their directory groups as they were
(the *directory hasn't seen* findings follow up).

**Email.** ``preferred_username``, then ``email``: it only fills a new
account's address. Entra's ``email`` claim is editable and unverified (the
"nOAuth" pattern), which is why the middleware never links by it.
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from django.http import HttpRequest

from .proxy import InvalidPrincipal, Principal

PRINCIPAL_HEADER = "X-MS-CLIENT-PRINCIPAL"
PRINCIPAL_ID_HEADER = "X-MS-CLIENT-PRINCIPAL-ID"
PRINCIPAL_IDP_HEADER = "X-MS-CLIENT-PRINCIPAL-IDP"
PRINCIPAL_NAME_HEADER = "X-MS-CLIENT-PRINCIPAL-NAME"

#: The role claim types Entra uses: v2 tokens, then v1.
ROLE_CLAIM_TYPES = ("roles", "http://schemas.microsoft.com/ws/2008/06/identity/claims/role")
OBJECT_ID_CLAIM_TYPES = ("http://schemas.microsoft.com/identity/claims/objectidentifier", "oid")
EMAIL_CLAIM_TYPES = (
    "preferred_username",
    "email",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn",
)
NAME_CLAIM_TYPES = ("name", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name")

#: Easy Auth's identity providers this reader signs in, and the provider name
#: they get in ``directory:<provider>``. Easy Auth's others (Google, GitHub…)
#: carry no directory roles: their principals are refused.
PROVIDERS = {"aad": "entra"}


def _decode(raw: str) -> dict[str, Any] | None:
    try:
        padded = raw.strip() + "=" * (-len(raw.strip()) % 4)
        data = json.loads(base64.b64decode(padded, validate=False))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _first(claims: dict[str, list[str]], types: tuple[str, ...]) -> str:
    for typ in types:
        for value in claims.get(typ, []):
            if value.strip():
                return value.strip()
    return ""


def read_principal(request: HttpRequest) -> Principal | None:
    """The Entra principal Easy Auth forwarded; ``None`` when there is none
    (an anonymous request Easy Auth let through). Raises
    :class:`~apps.access.providers.proxy.InvalidPrincipal` for headers that
    don't add up: not base64 JSON, another identity provider, no object id,
    an id header that disagrees with the principal's own claim, or an id
    header without a principal."""
    raw = request.headers.get(PRINCIPAL_HEADER)
    if not raw:
        if request.headers.get(PRINCIPAL_ID_HEADER):
            raise InvalidPrincipal(f"easyauth: {PRINCIPAL_ID_HEADER} without {PRINCIPAL_HEADER}")
        return None
    data = _decode(raw)
    if data is None:
        raise InvalidPrincipal(f"easyauth: {PRINCIPAL_HEADER} isn't base64 JSON")
    idp = (request.headers.get(PRINCIPAL_IDP_HEADER) or str(data.get("auth_typ") or "")).strip().lower()
    provider = PROVIDERS.get(idp)
    if provider is None:
        raise InvalidPrincipal(f"easyauth: identity provider {idp!r} isn't one this reader signs in")

    claims: dict[str, list[str]] = {}
    for claim in data.get("claims") or []:
        if isinstance(claim, dict) and isinstance(claim.get("typ"), str) and claim.get("val") is not None:
            claims.setdefault(claim["typ"], []).append(str(claim["val"]))

    header_subject = (request.headers.get(PRINCIPAL_ID_HEADER) or "").strip()
    claim_subject = _first(claims, OBJECT_ID_CLAIM_TYPES)
    if header_subject and claim_subject and header_subject.lower() != claim_subject.lower():
        raise InvalidPrincipal(f"easyauth: {PRINCIPAL_ID_HEADER} and the principal's oid claim disagree")
    subject = header_subject or claim_subject
    if not subject:
        raise InvalidPrincipal("easyauth: a principal with no object id")

    role_types = [str(data["role_typ"])] if data.get("role_typ") else []
    role_types += [t for t in ROLE_CLAIM_TYPES if t not in role_types]
    roles: list[str] | None = None
    for typ in role_types:
        if typ in claims:
            roles = roles if roles is not None else []
            roles += [r for r in claims[typ] if r not in roles]

    return Principal(
        provider=provider,
        subject=subject,
        roles=roles,
        email=_first(claims, EMAIL_CLAIM_TYPES),
        name=_first(claims, NAME_CLAIM_TYPES) or (request.headers.get(PRINCIPAL_NAME_HEADER) or "").strip(),
        claims=claims,
    )
