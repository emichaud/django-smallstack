"""Sign-in behind a trusted proxy: something in front of Django (Azure Easy
Auth, oauth2-proxy, Pomerium, Authelia, Cloudflare Access) has already signed
the person in and forwards who they are and their roles in request headers.

Two halves:

- a **reader**, ``request -> Principal | None``, that knows one proxy's header
  shape. ``SMALLSTACK_DIRECTORY_PRINCIPAL_READER`` names it by dotted path.
  Presets ship: :func:`apps.access.providers.easyauth.read_principal` (Azure
  App Service / Container Apps) and :func:`apps.access.providers.headers.read_principal`
  (plain headers, names set in settings). A project's own is a few lines.
  It returns ``None`` when the request carries no principal (an anonymous
  request the proxy let through) and raises :class:`InvalidPrincipal` when a
  principal is there but can't be read;
- :class:`TrustedProxyMiddleware`, which owns every trust and safety rule once,
  whatever the reader.

**Trust.** The proxy is supposed to strip these headers from what a client
sends. Anywhere a request can reach Django without passing through it (local
development, a container port reachable directly), anyone can send them and be
anyone. The middleware ignores them unless ``SMALLSTACK_DIRECTORY_PROXY_TRUSTED``
is on: turn it on only in the deployment the proxy fronts.

**The rules the middleware applies:**

- no principal (or not trusted): the request goes on as Django sees it, so a
  break-glass local sign-in still works where the proxy lets a request through
  without one;
- a principal that can't be read (:class:`InvalidPrincipal`: bad encoding, a
  subject that disagrees with itself, an identity provider the reader doesn't
  sign in): **403**, never "anonymous", so it can't fall back to whatever local
  session the browser also carries;
- a principal: :func:`~apps.access.directory.sign_in_or_refuse` by subject
  only. The email is never used to link the subject to an existing account (a
  proxy's email claim is often editable and unverified); it only fills in a
  new account's address. Refused (no recognised role, a missing roles claim, a
  deactivated account, a role that means two groups) is a 403. Otherwise
  ``request.user`` is that account, whoever the session said;
- under ``SMALLSTACK_DIRECTORY_PROXY_PUBLIC_PATHS`` a refused or unreadable
  principal is served as anonymous, never as the session's user;
- the principal is never written into Django's login session: a request
  without the headers is whoever the session says, usually anonymous;
- an unchanged principal is synced at most every
  ``SMALLSTACK_DIRECTORY_PROXY_RESYNC_SECONDS`` (the session remembers the last
  sync), and only while the identity still links that subject to that active
  account and a role is still recognised. A changed principal, another
  person, an unlinked identity or a deactivated account is looked at again at
  once.

Order: ``AuthenticationMiddleware`` → ``TrustedProxyMiddleware`` →
``ViewAsMiddleware``. ``manage.py check`` says when it isn't (``access.W011``),
when the setting is on without the middleware (``access.W010``) or without a
usable reader (``access.E002``, ``access.E003``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponseBase
from django.utils.module_loading import import_string

from apps.smallstack.exceptions import Refusal

logger = logging.getLogger(__name__)
_logged: set[str] = set()

#: The session key the middleware remembers its last sync under.
SESSION_KEY = "_smallstack_proxy_signin"

MIDDLEWARE_PATH = "apps.access.providers.proxy.TrustedProxyMiddleware"


@dataclass(frozen=True)
class Principal:
    """Who the proxy says the request is from."""

    #: The ``<provider>`` in ``directory:<provider>``: ``entra``, ``okta``…
    provider: str
    #: The provider's stable subject (Entra ``oid``, OIDC ``sub``). Never an email
    #: the person can change.
    subject: str
    #: ``None`` when no roles claim was sent at all (a misconfiguration: the
    #: sync changes nothing and the sign-in is refused); ``[]`` when the
    #: provider said the person holds none.
    roles: list[str] | None
    name: str = ""
    #: Fills a newly created account's address; never used to link.
    email: str = ""
    #: Everything else the reader saw, for a project's own use.
    claims: dict[str, list[str]] = field(default_factory=dict, repr=False)

    def fingerprint(self) -> str:
        """A digest of what a sign-in would act on, so an unchanged principal
        can skip the sync and a changed one can't."""
        payload = json.dumps([self.provider, self.subject, self.roles, self.email, self.name])
        return hashlib.sha256(payload.encode()).hexdigest()


class InvalidPrincipal(ValueError):
    """A reader found a principal it can't sign in. The middleware answers 403."""


PrincipalReader = Callable[[HttpRequest], "Principal | None"]


def trusted() -> bool:
    """``SMALLSTACK_DIRECTORY_PROXY_TRUSTED``: whether to believe the headers."""
    return bool(getattr(settings, "SMALLSTACK_DIRECTORY_PROXY_TRUSTED", False))


def reader_path() -> str:
    return str(getattr(settings, "SMALLSTACK_DIRECTORY_PRINCIPAL_READER", "") or "").strip()


def load_reader(path: str | None = None) -> PrincipalReader:
    """The reader ``SMALLSTACK_DIRECTORY_PRINCIPAL_READER`` names.
    ``ImproperlyConfigured`` when it's unset, can't be imported or isn't callable."""
    path = reader_path() if path is None else path
    if not path:
        raise ImproperlyConfigured(
            "SMALLSTACK_DIRECTORY_PROXY_TRUSTED is on but SMALLSTACK_DIRECTORY_PRINCIPAL_READER names no reader."
        )
    try:
        reader = import_string(path)
    except ImportError as exc:
        raise ImproperlyConfigured(f"SMALLSTACK_DIRECTORY_PRINCIPAL_READER {path!r} can't be imported: {exc}") from exc
    if not callable(reader):
        raise ImproperlyConfigured(f"SMALLSTACK_DIRECTORY_PRINCIPAL_READER {path!r} isn't callable.")
    return reader  # type: ignore[no-any-return]


def public_path(path: str) -> bool:
    return path.startswith(tuple(getattr(settings, "SMALLSTACK_DIRECTORY_PROXY_PUBLIC_PATHS", ())))


class TrustedProxyMiddleware:
    """Sign the proxy's principal in on every request, failing closed. See the
    module docstring for the rules; place it directly after
    ``AuthenticationMiddleware`` and before ``ViewAsMiddleware``."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if not trusted():
            return self.get_response(request)
        from django.contrib.auth.models import AnonymousUser

        public = public_path(request.path)
        reader = load_reader()  # misconfigured: a 500, never a request signed in by nothing
        try:
            found = reader(request)
        except InvalidPrincipal as exc:
            if str(exc) not in _logged:  # once per reason: a proxy sends the same headers every request
                _logged.add(str(exc))
                logger.warning("access: refusing a principal that can't be read: %s", exc)
            if public:
                request.user = AnonymousUser()
                return self.get_response(request)
            raise Refusal("The sign-in principal couldn't be read.") from None
        if found is None:
            return self.get_response(request)
        user = self._user_for(request, found)
        if user is None:
            if public:
                request.user = AnonymousUser()
                return self.get_response(request)
            raise Refusal("Your account has no role in this application.")
        request.user = user
        return self.get_response(request)

    @staticmethod
    def _user_for(request: HttpRequest, found: Principal) -> Any:
        from apps.access.directory import recognised_roles, sign_in_or_refuse
        from apps.access.models import DirectoryIdentity

        provider = (found.provider or "").strip().lower()
        subject = (found.subject or "").strip()
        session = getattr(request, "session", None)
        fingerprint = found.fingerprint()
        every = int(getattr(settings, "SMALLSTACK_DIRECTORY_PROXY_RESYNC_SECONDS", 300))
        if session is not None and every > 0:
            last = session.get(SESSION_KEY) or {}
            remembered = last.get("user")
            fresh = time.time() - float(last.get("at", 0)) < every
            if remembered is not None and last.get("fingerprint") == fingerprint and fresh:
                # The identity must still link this subject to this account (an
                # unlink takes effect at once) and a role must still be
                # recognised (a group's role removed on the page).
                still_linked = DirectoryIdentity.objects.filter(
                    provider=provider, subject=subject, user_id=remembered
                ).exists()
                user = get_user_model().objects.filter(pk=remembered, is_active=True).first()
                if user is not None and still_linked and recognised_roles(found.roles):
                    return user
        # link_by_email=False: a proxy's email claim is no proof of who holds the account.
        identity = sign_in_or_refuse(
            provider, subject, found.roles, email=found.email, name=found.name, link_by_email=False
        )
        if identity is None:
            if session is not None:
                session.pop(SESSION_KEY, None)
            return None
        if session is not None:
            session[SESSION_KEY] = {"fingerprint": fingerprint, "user": identity.user.pk, "at": time.time()}
        return identity.user
