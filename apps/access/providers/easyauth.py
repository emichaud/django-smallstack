"""Entra sign-in behind Azure App Service / Container Apps authentication
("Easy Auth").

Easy Auth signs the person in before the request reaches Django and forwards
who they are in headers:

- ``X-MS-CLIENT-PRINCIPAL``: base64 JSON, ``{"auth_typ": "aad", "role_typ":
  "<the claim type roles use>", "claims": [{"typ": ..., "val": ...}, ...]}``,
  one entry per value (several ``roles`` entries for several roles);
- ``X-MS-CLIENT-PRINCIPAL-ID``: the user's object id (``oid``), the subject;
- ``X-MS-CLIENT-PRINCIPAL-IDP``: the identity provider, ``aad`` for Entra.

:func:`principal` reads them into a :class:`Principal`; :class:`EasyAuthMiddleware`
signs that person in through :func:`~apps.access.directory.sign_in_or_refuse`
on every request and fails closed.

**Trust.** Easy Auth strips these headers from what a client sends, so behind
it they can't be forged. Anywhere else (local development, a container port
reachable without going through Easy Auth) anyone can send them and be anyone.
Both ignore the headers unless ``SMALLSTACK_EASYAUTH_TRUSTED`` is on; turn it on
only in the deployment where Easy Auth fronts every request.

**Roles.** Entra sends app roles in the ``roles`` claim (v2 tokens), or under
the ``…/claims/role`` URI (v1), and Easy Auth names the type it used in
``role_typ``; all three are read. No role claim at all is ``None``, never
``[]``: :func:`~apps.access.directory.sync_roles` then changes nothing, and the
middleware refuses. Entra leaves the claim out when the person holds no role,
so removing someone from every role refuses them at once but leaves their
directory groups as they were (the *directory hasn't seen* findings follow
up); ``[]`` only comes from a provider that sends an empty list.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponseBase

logger = logging.getLogger(__name__)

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
#: carry no directory roles.
PROVIDERS = {"aad": "entra"}

#: The session key the middleware remembers its last sync under.
SESSION_KEY = "_smallstack_easyauth"

_logged: set[str] = set()


def _log_once(key: str, msg: str, *args: Any) -> None:
    if key not in _logged:
        _logged.add(key)
        logger.warning(msg, *args)


@dataclass(frozen=True)
class Principal:
    """Who Easy Auth says the request is from."""

    provider: str
    subject: str
    #: ``None`` when no role claim was sent (see the module docstring).
    roles: list[str] | None
    email: str = ""
    name: str = ""
    #: Every claim, by type, each a list of its values.
    claims: dict[str, list[str]] = field(default_factory=dict, repr=False)

    def fingerprint(self) -> str:
        """A digest of what a sign-in would act on, so an unchanged claim can
        skip the sync and a changed one can't."""
        payload = json.dumps([self.provider, self.subject, self.roles, self.email, self.name])
        return hashlib.sha256(payload.encode()).hexdigest()


def trusted() -> bool:
    """``SMALLSTACK_EASYAUTH_TRUSTED``: whether to believe the headers."""
    return bool(getattr(settings, "SMALLSTACK_EASYAUTH_TRUSTED", False))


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


def principal(request: HttpRequest) -> Principal | None:
    """The Entra principal Easy Auth forwarded, or ``None``: not trusted, no
    principal (an anonymous request, where Easy Auth allows them), another
    identity provider, or headers that don't add up (logged once each)."""
    if not trusted():
        return None
    raw = request.headers.get(PRINCIPAL_HEADER)
    if not raw:
        return None
    data = _decode(raw)
    if data is None:
        _log_once("decode", "easyauth: %s isn't base64 JSON; treating the request as anonymous", PRINCIPAL_HEADER)
        return None
    idp = (request.headers.get(PRINCIPAL_IDP_HEADER) or str(data.get("auth_typ") or "")).strip().lower()
    provider = PROVIDERS.get(idp)
    if provider is None:
        _log_once(f"idp:{idp}", "easyauth: identity provider %r isn't one this reader signs in; anonymous", idp)
        return None

    claims: dict[str, list[str]] = {}
    for claim in data.get("claims") or []:
        if isinstance(claim, dict) and isinstance(claim.get("typ"), str) and claim.get("val") is not None:
            claims.setdefault(claim["typ"], []).append(str(claim["val"]))

    header_subject = (request.headers.get(PRINCIPAL_ID_HEADER) or "").strip()
    claim_subject = _first(claims, OBJECT_ID_CLAIM_TYPES)
    if header_subject and claim_subject and header_subject.lower() != claim_subject.lower():
        _log_once("subject", "easyauth: %s and the principal's oid claim disagree; refusing", PRINCIPAL_ID_HEADER)
        return None
    subject = header_subject or claim_subject
    if not subject:
        _log_once("no-subject", "easyauth: a principal with no object id; treating the request as anonymous")
        return None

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


class EasyAuthMiddleware:
    """Sign the Easy Auth principal in on every request, failing closed.

    Add right after ``AuthenticationMiddleware`` and set
    ``SMALLSTACK_EASYAUTH_TRUSTED`` in the deployment behind Easy Auth. Then:

    - no principal (or not trusted): the request goes on as Django sees it,
      so a break-glass local sign-in still works when Easy Auth lets it through;
    - a principal: :func:`~apps.access.directory.sign_in_or_refuse`; refused
      (no recognised role, a missing roles claim, a deactivated account) is a
      403, except under ``SMALLSTACK_EASYAUTH_PUBLIC_PATHS``; otherwise
      ``request.user`` is that account, whoever the session said.

    An unchanged claim is synced at most every
    ``SMALLSTACK_EASYAUTH_RESYNC_SECONDS`` (the session remembers the last
    one); a changed claim, a different person, or a deactivated account is
    looked at again at once.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        found = principal(request)
        if found is None:
            return self.get_response(request)
        user = self._user_for(request, found)
        if user is None:
            if request.path.startswith(tuple(getattr(settings, "SMALLSTACK_EASYAUTH_PUBLIC_PATHS", ()))):
                return self.get_response(request)
            raise PermissionDenied("Your account has no role in this application.")
        request.user = user
        return self.get_response(request)

    @staticmethod
    def _user_for(request: HttpRequest, found: Principal) -> Any:
        from apps.access.directory import sign_in_or_refuse

        session = getattr(request, "session", None)
        fingerprint = found.fingerprint()
        every = int(getattr(settings, "SMALLSTACK_EASYAUTH_RESYNC_SECONDS", 300))
        if session is not None and every > 0:
            last = session.get(SESSION_KEY) or {}
            remembered = last.get("user")
            fresh = time.time() - float(last.get("at", 0)) < every
            if remembered is not None and last.get("fingerprint") == fingerprint and fresh:
                user = get_user_model().objects.filter(pk=remembered, is_active=True).first()
                if user is not None:
                    return user
        identity = sign_in_or_refuse(found.provider, found.subject, found.roles, email=found.email, name=found.name)
        if identity is None:
            if session is not None:
                session.pop(SESSION_KEY, None)
            return None
        if session is not None:
            session[SESSION_KEY] = {"fingerprint": fingerprint, "user": identity.user.pk, "at": time.time()}
        return identity.user
