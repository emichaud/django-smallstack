"""Principal reader for a proxy that forwards plain headers: oauth2-proxy,
Pomerium, Authelia, Cloudflare Access-style setups. A preset for
:class:`~apps.access.providers.proxy.TrustedProxyMiddleware`::

    SMALLSTACK_DIRECTORY_PRINCIPAL_READER = "apps.access.providers.headers.read_principal"
    SMALLSTACK_DIRECTORY_HEADER_PROVIDER = "okta"              # directory:okta
    SMALLSTACK_DIRECTORY_HEADER_SUBJECT = "X-Forwarded-User"   # the stable subject (sub)
    SMALLSTACK_DIRECTORY_HEADER_ROLES = "X-Forwarded-Groups"
    SMALLSTACK_DIRECTORY_HEADER_ROLES_SEPARATOR = ","
    SMALLSTACK_DIRECTORY_HEADER_EMAIL = "X-Forwarded-Email"
    SMALLSTACK_DIRECTORY_HEADER_NAME = "X-Forwarded-Preferred-Username"

- no subject header: no principal (``None``), the request goes on anonymous;
- a roles header without a subject: :class:`InvalidPrincipal` (403);
- no roles header at all: ``roles=None`` (refused, nothing changed); an empty
  one: ``[]`` (the provider said none).

Pick a subject header carrying the provider's stable id (oauth2-proxy's
``X-Forwarded-User`` is the ``sub`` with ``--user-id-claim=sub``), not an email
the person can change. Trust is the middleware's: the proxy must strip these
headers from what clients send.
"""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest

from .proxy import InvalidPrincipal, Principal

DEFAULTS = {
    "SMALLSTACK_DIRECTORY_HEADER_PROVIDER": "proxy",
    "SMALLSTACK_DIRECTORY_HEADER_SUBJECT": "X-Forwarded-User",
    "SMALLSTACK_DIRECTORY_HEADER_ROLES": "X-Forwarded-Groups",
    "SMALLSTACK_DIRECTORY_HEADER_ROLES_SEPARATOR": ",",
    "SMALLSTACK_DIRECTORY_HEADER_EMAIL": "X-Forwarded-Email",
    "SMALLSTACK_DIRECTORY_HEADER_NAME": "",
}


def _setting(name: str) -> str:
    value = getattr(settings, name, None)
    return str(DEFAULTS[name] if value is None else value)


def _header(request: HttpRequest, setting: str) -> str | None:
    name = _setting(setting).strip()
    if not name:
        return None
    value = request.headers.get(name)
    return None if value is None else value.strip()


def read_principal(request: HttpRequest) -> Principal | None:
    """The principal in the configured headers, or ``None`` when there is no
    subject header; see the module docstring."""
    subject = _header(request, "SMALLSTACK_DIRECTORY_HEADER_SUBJECT")
    raw_roles = _header(request, "SMALLSTACK_DIRECTORY_HEADER_ROLES")
    if not subject:
        if raw_roles is not None or subject == "":
            raise InvalidPrincipal("headers: a principal without a subject")
        return None
    roles: list[str] | None = None
    if raw_roles is not None:
        separator = _setting("SMALLSTACK_DIRECTORY_HEADER_ROLES_SEPARATOR") or ","
        roles = []
        for role in raw_roles.split(separator):
            role = role.strip()
            if role and role not in roles:
                roles.append(role)
    return Principal(
        provider=_setting("SMALLSTACK_DIRECTORY_HEADER_PROVIDER").strip().lower() or "proxy",
        subject=subject,
        roles=roles,
        email=_header(request, "SMALLSTACK_DIRECTORY_HEADER_EMAIL") or "",
        name=_header(request, "SMALLSTACK_DIRECTORY_HEADER_NAME") or "",
    )
