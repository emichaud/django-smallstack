"""OAuth 2.0 endpoints for MCP: discovery, DCR, authorize, token, revoke.

These are the Claude.ai-compatible surface. Several behaviors look surprising
in isolation but each one is required by a real client we've already shipped
to:

- PRM `resource` MUST NOT have a trailing slash — Claude.ai literally sends
  `resource=https://host/mcp` in its authorize call and compares verbatim.
- DCR is stateless; we don't persist the client. PKCE binds everything that
  matters at /authorize anyway.
- The consent page needs `form-action <redirect_uri_origin>` in its CSP or
  the browser silently blocks the post-Authorize redirect to Claude.ai.
- Claude Desktop / Claude Code register a private-use scheme callback
  (`claude://claude.ai/mcp-auth-callback/...`, RFC 8252 §7.1), so the
  redirect guard allows the schemes in `MCP_OAUTH_NATIVE_REDIRECT_SCHEMES`
  and the 302 goes out through `_OAuthRedirect` (Django's stock redirect
  refuses non-http schemes with DisallowedRedirect).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode, urlparse

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from apps.accounts.models import User
from apps.smallstack.logging import has_control_chars, has_control_or_format_chars
from apps.smallstack.models import APIToken
from apps.smallstack.nul_guard import checks_own_nul

from .forms import ConsentForm
from .models import OAuthAuthorizationCode, expire_unredeemed_codes
from .oauth import absolute_url, issuer_url, verify_pkce

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Discovery: AS metadata + PRM metadata
# ---------------------------------------------------------------------------


def authorization_server_metadata(request: HttpRequest) -> JsonResponse:
    """RFC 8414 — Authorization Server Metadata."""
    issuer = issuer_url(request)
    body = {
        "issuer": issuer,
        "authorization_endpoint": absolute_url(request, "/mcp/oauth/authorize"),
        "token_endpoint": absolute_url(request, "/mcp/oauth/token"),
        "registration_endpoint": absolute_url(request, "/mcp/oauth/register"),
        "revocation_endpoint": absolute_url(request, "/mcp/oauth/revoke"),
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["read", "write"],
    }
    return JsonResponse(body)


def protected_resource_metadata(request: HttpRequest) -> JsonResponse:
    """RFC 9728 — Protected Resource Metadata.

    `resource` MUST NOT have a trailing slash. Claude.ai compares this
    verbatim to its own `resource=` param in /authorize.
    """
    body = {
        "resource": absolute_url(request, "/mcp"),  # NO trailing slash
        "authorization_servers": [issuer_url(request)],
        "scopes_supported": ["read", "write"],
        "bearer_methods_supported": ["header"],
    }
    return JsonResponse(body)


# ---------------------------------------------------------------------------
# Dynamic Client Registration (RFC 7591)
# ---------------------------------------------------------------------------


def _metadata_error(description: str) -> JsonResponse:
    return JsonResponse({"error": "invalid_client_metadata", "error_description": description}, status=400)


@checks_own_nul  # RFC 6749 errors (refuses NUL and controls itself, H1-7)
@csrf_exempt
@require_http_methods(["POST"])
def register(request: HttpRequest) -> JsonResponse:
    """Stateless DCR — we trust PKCE to bind everything at /authorize.

    Nothing is stored, but each ``redirect_uri`` is held to the rule /authorize
    applies (:func:`_parse_redirect_uri`), so a client learns at registration
    that a URI will be refused (RFC 7591 §3.2.2 ``invalid_redirect_uri``). Any
    other malformed metadata (a body that isn't a JSON object, a field of the
    wrong type) is ``invalid_client_metadata``: a 400, never a 500.
    """
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return _metadata_error("the body must be a JSON object")
    if not isinstance(payload, dict):
        return _metadata_error("the body must be a JSON object")

    raw_name = payload.get("client_name")
    if raw_name is not None and not isinstance(raw_name, str):
        return _metadata_error("client_name must be a string")
    if raw_name and has_control_chars(raw_name):  # echoed back and logged (H3-3)
        return _metadata_error("client_name must not contain control characters")
    client_name = (raw_name or "").strip()[:200] or "anonymous"
    redirect_uris = payload.get("redirect_uris")
    if redirect_uris is None:
        redirect_uris = []
    if not isinstance(redirect_uris, list) or not all(isinstance(uri, str) for uri in redirect_uris):
        return JsonResponse(
            {"error": "invalid_redirect_uri", "error_description": "redirect_uris must be a list of strings"},
            status=400,
        )
    for uri in redirect_uris:
        why = _check_redirect_uri(uri)
        if isinstance(why, str):
            logger.warning("OAUTH REGISTER reject reason=redirect_uri")
            return JsonResponse({"error": "invalid_redirect_uri", "error_description": why}, status=400)

    client_id = f"mcp_{secrets.token_urlsafe(12)}"
    logger.info(
        "OAUTH REGISTER client_id=%s redirect_uris=%s client_name=%r",
        client_id, redirect_uris, client_name,
    )
    return JsonResponse(
        {
            "client_id": client_id,
            "client_id_issued_at": int(timezone.now().timestamp()),
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
        },
        status=201,
    )


# ---------------------------------------------------------------------------
# /authorize — consent page (GET) + decision (POST)
# ---------------------------------------------------------------------------


# Never a native-app callback, even when listed in MCP_OAUTH_NATIVE_REDIRECT_SCHEMES:
# schemes that run code or read local data in the browser, and the web schemes,
# which keep their own rules below (https for any host, http on loopback only).
# Listing ``http`` there must not lift the loopback rule.
_NEVER_NATIVE_SCHEMES = frozenset(
    {
        "javascript", "vbscript", "data", "file", "blob", "about", "filesystem",
        "http", "https", "ws", "wss", "ftp",
    }
)
# RFC 3986 scheme syntax, two characters or more: a lone letter is a Windows
# drive (``c:/Windows``), never an app's scheme.
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]+\Z")


def native_redirect_schemes() -> tuple[frozenset[str], list[str]]:
    """The private-use schemes accepted as a ``redirect_uri``, and the entries ignored.

    ``MCP_OAUTH_NATIVE_REDIRECT_SCHEMES`` may be a list or a comma-separated
    string (a bare ``"claude"`` in a settings file is one scheme, not six
    letters); ``claude:`` and ``claude://`` read as ``claude``. An entry that
    isn't a valid scheme, or is one of ``_NEVER_NATIVE_SCHEMES``, is ignored and
    returned so ``mcp_server.W001`` can name it.
    """
    raw = getattr(settings, "MCP_OAUTH_NATIVE_REDIRECT_SCHEMES", ("claude",))
    if raw is None:
        raw = ()
    elif isinstance(raw, str):
        raw = raw.split(",")
    accepted: set[str] = set()
    ignored: list[str] = []
    for item in raw:
        text = str(item).strip()
        scheme = text.lower().removesuffix("//").removesuffix(":")
        if not scheme:
            continue
        if scheme in _NEVER_NATIVE_SCHEMES or not _SCHEME_RE.match(scheme):
            ignored.append(text)
        else:
            accepted.add(scheme)
    return frozenset(accepted), ignored


def _native_redirect_schemes() -> frozenset[str]:
    return native_redirect_schemes()[0]


# Every character a redirect_uri may hold: printable ASCII, minus the space,
# the backslash (a browser reads it as ``/`` in an http(s) URL) and ``#`` (RFC
# 6749 §3.1.2: the redirection endpoint MUST NOT include a fragment). Checked on
# the raw string, before ``urlparse`` — which strips leading control characters
# and removes tabs and newlines — so what is validated is exactly what is
# redirected to.
_URI_CHARS_RE = re.compile(r"^[!-~]+\Z")
# The authority, once checked: a host (a DNS name or IPv4 address, or a
# bracketed IPv6 literal) and an optional port. No userinfo (``user@``), so the
# destination shown on the consent page is the one the code goes to; nothing a
# CSP would read as another source or directive (whitespace, ``;``, ``,``, ``*``).
_AUTHORITY_RE = re.compile(
    r"^(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])"
    r"(?::(?P<port>[0-9]{1,5}))?\Z"
)


@dataclass(frozen=True)
class _RedirectTarget:
    """A ``redirect_uri`` that passed :func:`_parse_redirect_uri`."""

    uri: str  # the exact string to redirect to
    scheme: str  # lower case
    authority: str  # ``host[:port]``, host in lower case; "" for ``com.example.app:/cb``

    @property
    def origin(self) -> str:
        """The CSP source for the consent form (``scheme://host[:port]``, or a
        bare ``scheme:`` for a callback with no authority)."""
        return f"{self.scheme}://{self.authority}" if self.authority else f"{self.scheme}:"

    @property
    def csp_expressible(self) -> bool:
        """Whether a CSP source expression can name this origin. The host-source
        grammar has no IPv6 literals, so ``http://[::1]:8765`` is an invalid
        source the browser ignores, and ``form-action`` would block the 302."""
        return not self.authority.startswith("[")

    @property
    def shown(self) -> str:
        """What the consent page shows as the code's destination."""
        if self.scheme in ("http", "https"):
            return self.authority
        return self.origin


def _parse_redirect_uri(redirect_uri: str) -> _RedirectTarget | None:
    """Guard against authorization-code interception via a poisoned
    ``redirect_uri`` (open redirect); ``None`` refuses it.

    Per RFC 8252: allow ``https`` for any host; allow ``http`` only for
    loopback (native/desktop clients); allow the private-use schemes listed in
    ``MCP_OAUTH_NATIVE_REDIRECT_SCHEMES`` (default ``claude``, the Claude
    Desktop / Claude Code callback); reject every other scheme
    (``javascript:``, ``data:``, ``file:``, unlisted custom) and non-loopback
    ``http``. DCR is stateless, so we can't exact-match a registered URI —
    this check, mandatory PKCE (S256), and showing the destination on the
    consent page are the defense.

    The whole string is held to URI characters first (no whitespace, control
    characters, backslash or fragment), and the authority to ``host[:port]``
    (no userinfo), so the string redirected to, the CSP built from it and the
    destination shown all name the same place.
    """
    checked = _check_redirect_uri(redirect_uri)
    return checked if isinstance(checked, _RedirectTarget) else None


# Why a redirect_uri is refused: one sentence per rule, the same at registration,
# /authorize and the consent POST (G3-8: a fragment was refused "for its scheme").
_WHY_EMPTY = "redirect_uri is required"
_WHY_CHARS = "redirect_uri must not contain spaces, control characters or non-ASCII characters"
_WHY_BACKSLASH = "redirect_uri must not contain a backslash"
_WHY_FRAGMENT = "redirect_uri must not contain a #fragment (RFC 6749 §3.1.2)"
_WHY_USERINFO = "redirect_uri must not contain user@ before the host"
_WHY_AUTHORITY = "redirect_uri's authority must be a plain host[:port]"
_WHY_PORT = "redirect_uri's port must be a number from 0 to 65535"
_WHY_SCHEME = (
    "redirect_uri must be https, http on a loopback host (127.0.0.1, [::1] or localhost), "
    "or an app scheme this server allows (MCP_OAUTH_NATIVE_REDIRECT_SCHEMES)"
)


def _check_redirect_uri(redirect_uri: str) -> _RedirectTarget | str:
    """:func:`_parse_redirect_uri`'s rules, giving the target or the sentence
    saying which rule refused it."""
    if not redirect_uri:
        return _WHY_EMPTY
    if not _URI_CHARS_RE.match(redirect_uri):
        return _WHY_CHARS
    if "\\" in redirect_uri:
        return _WHY_BACKSLASH
    if "#" in redirect_uri:
        return _WHY_FRAGMENT
    try:
        parsed = urlparse(redirect_uri)
    except ValueError:
        # "Invalid IPv6 URL": a bracket urlparse can't place (``https://[1.2.3.4]``).
        return _WHY_AUTHORITY
    try:
        port = parsed.port  # raises on a port out of range or not a number
    except ValueError:
        # ``http://[::1]@evil.com`` parses with "evil.com" as its port: say userinfo.
        return _WHY_USERINFO if "@" in parsed.netloc else _WHY_PORT
    scheme = parsed.scheme.lower()
    if not scheme:
        return _WHY_SCHEME
    authority = ""
    if parsed.netloc:
        match = _AUTHORITY_RE.match(parsed.netloc)
        if not match:
            return _WHY_USERINFO if "@" in parsed.netloc else _WHY_AUTHORITY
        host = match.group("host").lower()
        authority = host if port is None else f"{host}:{port}"
    target = _RedirectTarget(uri=redirect_uri, scheme=scheme, authority=authority)
    if scheme in _native_redirect_schemes():
        # RFC 8252 §7.1 private-use URIs may have no authority
        # (``com.example.app:/cb``) — only require a path or host.
        return target if (authority or parsed.path) else _WHY_SCHEME
    if not authority:
        return _WHY_SCHEME
    if scheme == "https":
        return target
    if scheme == "http" and (parsed.hostname or "").lower() in ("127.0.0.1", "::1", "localhost"):
        return target
    return _WHY_SCHEME


def _is_safe_redirect_uri(redirect_uri: str) -> bool:
    """Whether ``redirect_uri`` passes :func:`_parse_redirect_uri`."""
    return _parse_redirect_uri(redirect_uri) is not None


class _OAuthRedirect(HttpResponseRedirect):
    """302 to a redirect_uri already vetted by ``_is_safe_redirect_uri``.

    Django's HttpResponseRedirect only allows http/https/ftp; widen it to the
    configured native-app schemes so ``claude://`` callbacks don't 500.
    """

    def __init__(self, redirect_to: str) -> None:
        self.allowed_schemes = ["http", "https", *sorted(_native_redirect_schemes())]
        super().__init__(redirect_to)




def _invalid_redirect_response(redirect_uri: str, client_id: str) -> JsonResponse:
    why = _check_redirect_uri(redirect_uri)
    try:
        scheme = urlparse(redirect_uri).scheme.lower()
    except ValueError:
        scheme = ""
    # The scheme, never the whole URI: a refused redirect_uri may carry anything.
    logger.warning("OAUTH AUTHORIZE reject reason=redirect_uri scheme=%s client_id=%s", scheme or "-", client_id)
    return JsonResponse(
        {
            "error": "invalid_request",
            "error_description": why if isinstance(why, str) else _WHY_SCHEME,
        },
        status=400,
    )


# Control characters (the log formatter's set, H1-7) and invisible format
# characters (H3-3) are refused in every value /authorize and /token take from
# the request: a NUL is refused by Postgres (a 500), a newline would start a
# forged line in a text log, and a client_id becomes the name of the token
# people see in the token manager, where a zero-width or tag character would
# make two clients look the same.


def _length_refusal(**params: str) -> JsonResponse | None:
    """A 400 naming the first parameter longer than the authorization code's
    column for it (``client_id`` 64, ``scope`` 200, ``redirect_uri`` 200), or
    ``None``. Checked at the GET, so no consent page is shown for a request
    the POST can't store, and again at the POST, before anything is minted:
    Postgres refused the over-long value after the token had been created,
    leaving it orphaned (evaluation 56, P1-6)."""
    for name, value in params.items():
        limit = getattr(OAuthAuthorizationCode._meta.get_field(name), "max_length", None)
        if limit is not None and len(value) > limit:
            logger.warning("OAUTH reject reason=too_long param=%s length=%d", name, len(value))
            return JsonResponse(
                {"error": "invalid_request", "error_description": f"{name} must be at most {limit} characters"},
                status=400,
            )
    return None


def _control_char_refusal(**params: str) -> JsonResponse | None:
    """A 400 naming the first parameter that holds a control or format character, or ``None``."""
    for name, value in params.items():
        if has_control_or_format_chars(value):
            logger.warning("OAUTH reject reason=control_chars param=%s", name)
            return JsonResponse(
                {"error": "invalid_request", "error_description": f"{name} must not contain control characters"},
                status=400,
            )
    return None


# RFC 7636 §4.2: an S256 challenge is BASE64URL(SHA256(verifier)) with no
# padding, exactly 43 characters of the base64url alphabet. ``plain`` isn't
# offered (``code_challenge_methods_supported`` is ``["S256"]``).
_S256_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}\Z")


def _challenge_refusal(code_challenge: str, method: str) -> JsonResponse | None:
    """A 400 for a ``code_challenge`` that can't be redeemed, before anything is
    minted; ``None`` when it is a well-formed S256 challenge."""
    if method != "S256":
        return JsonResponse({"error": "invalid_request", "error_description": "S256 required"}, status=400)
    if not _S256_CHALLENGE_RE.match(code_challenge):
        return JsonResponse(
            {
                "error": "invalid_request",
                "error_description": "code_challenge must be an S256 challenge: 43 base64url characters (RFC 7636)",
            },
            status=400,
        )
    return None


def _redirect_url(target: _RedirectTarget, **params: str) -> str:
    sep = "&" if "?" in target.uri else "?"
    return f"{target.uri}{sep}{urlencode(params)}"


def _redirect_with(target: _RedirectTarget, **params: str) -> _OAuthRedirect:
    """302 to the validated ``redirect_uri`` with ``params`` added to its query."""
    return _OAuthRedirect(_redirect_url(target, **params))


def _send_back(request: HttpRequest, target: _RedirectTarget, **params: str) -> HttpResponse:
    """The consent POST's answer: a 302 to the redirect target, or, for a host
    CSP can't name (an IPv6 literal such as ``[::1]``, RFC 8252 §7.3), a page
    that moves on with a ``Refresh`` header and a link. ``form-action`` governs
    the form's submission and its redirects, so a 302 there would be blocked;
    the refresh is a navigation of its own."""
    if target.csp_expressible:
        return _redirect_with(target, **params)
    url = _redirect_url(target, **params)
    resp = render(
        request,
        "mcp/oauth_continue.html",
        {
            "redirect_url": url,
            "redirect_host": target.shown,
            "base_template": getattr(settings, "MCP_BASE_TEMPLATE", "website/base.html"),
        },
    )
    resp["Refresh"] = f"0;url={url}"
    resp["Cache-Control"] = "no-store"
    resp["Referrer-Policy"] = "no-referrer"
    return resp


def _add_csp_for_redirect(resp: HttpResponse, target: _RedirectTarget) -> HttpResponse:
    """Allow the post-Authorize form to navigate to the redirect target's origin,
    built from its validated scheme and ``host[:port]`` only. A private-use
    callback with no authority (``com.example.app:/cb``) is matched by a bare
    scheme-source; an IPv6 literal, which no source can name, adds nothing
    (see :func:`_send_back`)."""
    # An IPv6 literal can't be a CSP source (the browser would ignore it, with a
    # console error); the POST answers such a target without a redirect.
    origin = f" {target.origin}" if target.csp_expressible else ""
    # django-csp middleware sets the header from settings — override per-response.
    # Mirrors settings.CONTENT_SECURITY_POLICY except form-action; keep the two
    # in step (the base-uri/object-src hardening was once lost here).
    resp["Content-Security-Policy"] = (
        f"default-src 'self'; "
        f"script-src 'self'; "
        f"style-src 'self' 'unsafe-inline' https:; "
        f"img-src 'self' data: https:; "
        f"font-src 'self' https: data:; "
        f"connect-src 'self'; "
        f"form-action 'self'{origin}; "
        f"frame-ancestors 'none'; "
        f"base-uri 'self'; "
        f"object-src 'none'"
    )
    return resp


def _response_type_refusal(response_type: str | None) -> JsonResponse | None:
    """A 400 ``unsupported_response_type`` (RFC 6749 §4.1.2.1) for anything but
    ``code``, the one flow offered (``response_types_supported``); the implicit
    ``token`` and junk like ``code\x00`` used to reach the consent page and,
    allowed, mint a code (evaluation 56, P1-15). Claude.ai, Claude Desktop and
    every MCP client send ``response_type=code``; a request without the
    parameter is still served, as before, so no client that omits it breaks."""
    if response_type is None or response_type == "code":
        return None
    return JsonResponse(
        {
            "error": "unsupported_response_type",
            "error_description": "only response_type=code (the authorization code flow, with PKCE) is supported",
        },
        status=400,
    )


# Not csrf_exempt: the consent POST is cookie-authenticated and mints a token,
# so it is exactly what CSRF protection is for. The template renders
# {% csrf_token %}. Only /register, /token and /revoke — which are not
# cookie-authenticated — are exempt.
@checks_own_nul  # RFC 6749 errors (refuses NUL and controls itself, H1-7)
class AuthorizeView(View):
    """OAuth authorize endpoint. login_required via decorator on get/post."""

    @staticmethod
    def _tokens_url() -> str:
        """Resolve where the consent page sends users for token management.

        Prefers the self-service tokenmgr surface (any authenticated user
        can manage their own tokens). Falls back to the staff-only
        Explorer view if tokenmgr isn't installed — so downstream projects
        that don't install apps.tokenmgr still get a valid link.
        """
        try:
            from django.urls import NoReverseMatch, reverse

            return reverse("tokenmgr:tokens-list")
        except (ImportError, NoReverseMatch):
            return "/explorer/auth/apitoken/"

    @method_decorator(login_required)
    def get(self, request: HttpRequest) -> HttpResponse:
        params = request.GET
        client_id = params.get("client_id", "")
        redirect_uri = params.get("redirect_uri", "")
        code_challenge = params.get("code_challenge", "")
        code_challenge_method = params.get("code_challenge_method", "S256")
        state = params.get("state", "")
        scope = params.get("scope", "read")

        if not client_id or not redirect_uri or not code_challenge:
            return JsonResponse(
                {"error": "invalid_request", "error_description": "missing required params"},
                status=400,
            )
        refusal = _response_type_refusal(params.get("response_type"))
        if refusal is not None:
            return refusal
        refusal = _control_char_refusal(client_id=client_id, state=state, scope=scope) or _length_refusal(
            client_id=client_id, scope=scope, redirect_uri=redirect_uri
        )
        if refusal is not None:
            return refusal
        target = _parse_redirect_uri(redirect_uri)
        if target is None:
            return _invalid_redirect_response(redirect_uri, client_id)
        refusal = _challenge_refusal(code_challenge, code_challenge_method)
        if refusal is not None:
            return refusal

        return self._consent_page(
            request,
            ConsentForm(owner=request.user, access_level=_access_level(request.user, scope)),
            client_id=client_id,
            target=target,
            code_challenge=code_challenge,
            state=state,
            scope=scope,
        )

    def _consent_page(
        self,
        request: HttpRequest,
        form: ConsentForm,
        *,
        client_id: str,
        target: _RedirectTarget,
        code_challenge: str,
        state: str,
        scope: str,
    ) -> HttpResponse:
        ctx = {
            "form": form,
            "group_choices": form.choices(),
            "client_id": client_id,
            "redirect_uri": target.uri,
            # Shown prominently on the consent page so the user can see where
            # the authorization code will be sent and detect a poisoned URI.
            "redirect_host": target.shown,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
            "scope": scope,
            "scope_human": _scope_to_prose(scope),
            "user": request.user,
            "base_template": getattr(settings, "MCP_BASE_TEMPLATE", "website/base.html"),
            # Self-service token mgmt — works for any authenticated user.
            # Falls back to Explorer (staff-only) if tokenmgr isn't installed.
            "tokens_url": self._tokens_url(),
        }
        resp = render(request, "mcp/authorize.html", ctx)
        return _add_csp_for_redirect(resp, target)

    @method_decorator(login_required)
    def post(self, request: HttpRequest) -> HttpResponse:
        post = request.POST
        client_id = post.get("client_id", "")
        redirect_uri = post.get("redirect_uri", "")
        code_challenge = post.get("code_challenge", "")
        state = post.get("state", "")
        scope = post.get("scope", "read")
        decision = post.get("decision", "deny")

        # Checked first, so nothing below logs, mints or redirects with them.
        refusal = _control_char_refusal(client_id=client_id, state=state, scope=scope) or _length_refusal(
            client_id=client_id, scope=scope, redirect_uri=redirect_uri
        )
        if refusal is not None:
            return refusal
        # Never 302 to an unvalidated redirect_uri — not even the deny path.
        target = _parse_redirect_uri(redirect_uri)
        if target is None:
            return _invalid_redirect_response(redirect_uri, client_id)

        if decision != "allow":
            logger.info(
                "OAUTH AUTHORIZE denied user_pk=%s client_id=%s",
                getattr(request.user, "pk", None), client_id,
            )
            return _send_back(request, target, error="access_denied", state=state)

        # What the GET asks, asked again: the POST is what mints, and a code
        # without a client, or with a challenge no verifier can match, can never
        # be redeemed.
        if not client_id or not code_challenge:
            return JsonResponse(
                {"error": "invalid_request", "error_description": "missing required params"},
                status=400,
            )
        refusal = _challenge_refusal(code_challenge, post.get("code_challenge_method", "S256"))
        if refusal is not None:
            return refusal

        access_level = _access_level(request.user, scope)
        form = ConsentForm(post, owner=request.user, access_level=access_level)
        if not form.is_valid():
            # Ask again rather than guess: nothing is minted.
            return self._consent_page(
                request,
                form,
                client_id=client_id,
                target=target,
                code_challenge=code_challenge,
                state=state,
                scope=scope,
            )
        groups = form.chosen_groups()

        prefix = getattr(settings, "MCP_TOKEN_NAME_PREFIX", "MCP")
        name_limit = APIToken._meta.get_field("name").max_length or 100
        expire_unredeemed_codes()
        code = secrets.token_urlsafe(32)
        # The token and its code together or neither: a token minted without a
        # code that redeems it is a live credential nobody holds (P1-6).
        with transaction.atomic():
            token, raw_key = APIToken.create_token(
                user=request.user,
                name=f"{prefix} — {client_id}"[:name_limit],
                description=f"Auto-minted via OAuth (scope={scope})",
                token_type="oauth",  # distinguish from human-minted; round-2 §4.7
                access_level=access_level,
                groups=groups,
            )
            OAuthAuthorizationCode.objects.create(
                code=code,
                user=cast("User", request.user),  # @login_required guarantees an authenticated User
                api_token=token,
                raw_key=raw_key,
                redirect_uri=target.uri,
                code_challenge=code_challenge,
                code_challenge_method="S256",
                scope=scope,
                client_id=client_id,
            )

        logger.info(
            "OAUTH AUTHORIZE allowed user_pk=%s client_id=%s token_pk=%s redirect_uri=%s groups=%s",
            request.user.pk, client_id, token.pk, target.origin,
            "-" if groups is None else ",".join(str(g.pk) for g in groups),
        )
        return _send_back(request, target, code=code, state=state)


def _access_level(user: Any, scope: str) -> str:
    """The level a connection asking for ``scope`` gets, capped by the user's
    role — mirrors tokenmgr's clean_access_level, so OAuth can't hand a
    non-staff user a staff-tier token just because they asked for write scope."""
    return "staff" if "write" in scope.split() and user.is_staff else "readonly"


def _scope_to_prose(scope: str) -> list[str]:
    scopes = [s for s in (scope or "").split() if s]
    mapping = {
        "read": "Read — list and view your data",
        "write": "Write — create, edit, and delete records on your behalf",
    }
    return [mapping.get(s, s) for s in scopes] or ["Read — list and view your data"]


# ---------------------------------------------------------------------------
# /token — code exchange
# ---------------------------------------------------------------------------


@checks_own_nul  # RFC 6749 errors (refuses NUL and controls itself, H1-7)
@csrf_exempt
@require_http_methods(["POST"])
def token(request: HttpRequest) -> JsonResponse:
    grant_type = request.POST.get("grant_type", "")
    if grant_type != "authorization_code":
        return JsonResponse({"error": "unsupported_grant_type"}, status=400)

    code = request.POST.get("code", "")
    code_verifier = request.POST.get("code_verifier", "")
    client_id = request.POST.get("client_id", "")
    req_redirect = request.POST.get("redirect_uri", "")

    # Bad input is a 400, never a 500 (a NUL is refused by some databases), and
    # never a raw newline in the log lines below.
    refusal = _control_char_refusal(
        code=code, code_verifier=code_verifier, client_id=client_id, redirect_uri=req_redirect
    )
    if refusal is not None:
        return refusal
    # A public client identifies itself here (RFC 6749 §4.1.3).
    if not client_id:
        logger.warning("OAUTH TOKEN reject reason=missing_client_id")
        return JsonResponse(
            {"error": "invalid_request", "error_description": "client_id is required"}, status=400
        )

    try:
        row = OAuthAuthorizationCode.objects.select_related("api_token", "user").get(code=code)
    except OAuthAuthorizationCode.DoesNotExist:
        logger.warning("OAUTH TOKEN reject reason=unknown_code client_id=%s", client_id)
        return JsonResponse({"error": "invalid_grant", "error_description": "Unknown code"}, status=400)

    # The code was issued to one client; another may not redeem it (RFC 6749
    # §4.1.3). Refused before the claim, so the rightful client still can.
    if client_id != row.client_id:
        logger.warning("OAUTH TOKEN reject reason=client_id_mismatch client_id=%s", client_id)
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "Code was issued to another client"}, status=400
        )

    # If the client sends redirect_uri at /token (RFC 6749 §4.1.3), it must
    # match the one bound to the code at /authorize. Defense in depth against
    # code interception. Omitted is tolerated for client compatibility.
    if req_redirect and req_redirect != row.redirect_uri:
        logger.warning("OAUTH TOKEN reject reason=redirect_uri_mismatch client_id=%s", client_id)
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "redirect_uri mismatch"}, status=400
        )

    if row.used_at is not None:
        logger.warning("OAUTH TOKEN reject reason=code_reused client_id=%s", client_id)
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "Code already used"}, status=400
        )

    ttl = int(getattr(settings, "MCP_OAUTH_CODE_TTL_SECONDS", 600))
    age = (timezone.now() - row.created_at).total_seconds()
    if age > ttl:
        logger.warning("OAUTH TOKEN reject reason=code_expired client_id=%s", client_id)
        expire_unredeemed_codes()
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "Code expired"}, status=400
        )

    if not verify_pkce(code_verifier, row.code_challenge, "S256"):
        logger.warning("OAUTH TOKEN reject reason=pkce_mismatch client_id=%s", client_id)
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "PKCE verification failed"}, status=400
        )

    raw_key = row.raw_key

    # One-shot: atomically claim the code. A single conditional UPDATE
    # (WHERE used_at IS NULL) is the source of truth, so two concurrent
    # redemptions can't both pass the check-then-act window above — exactly one
    # wins and the loser gets invalid_grant (RFC 6749 §4.1.2).
    claimed = OAuthAuthorizationCode.objects.filter(
        pk=row.pk, used_at__isnull=True
    ).update(used_at=timezone.now(), raw_key="")
    if not claimed:
        logger.warning("OAUTH TOKEN reject reason=code_reused_race client_id=%s", client_id)
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "Code already used"}, status=400
        )
    if not raw_key:
        return JsonResponse(
            {"error": "invalid_grant", "error_description": "Key already revealed"}, status=400
        )

    logger.info(
        "OAUTH TOKEN issued user_pk=%s token_pk=%s scope=%s",
        row.user.pk, row.api_token.pk, row.scope,
    )
    return JsonResponse(
        {
            "access_token": raw_key,
            "token_type": "Bearer",
            "scope": row.scope or "read",
        }
    )


# ---------------------------------------------------------------------------
# /revoke — RFC 7009
# ---------------------------------------------------------------------------


@checks_own_nul  # RFC 7009: a token that can't be one is answered 200 like any unknown token
@csrf_exempt
@require_http_methods(["POST"])
def revoke(request: HttpRequest) -> HttpResponse:
    raw_key = request.POST.get("token", "")
    if raw_key and "\x00" not in raw_key:
        user, tok = APIToken.authenticate(raw_key)
        if tok is not None:
            tok.revoke()
            logger.info("OAUTH REVOKE token_pk=%s user_pk=%s", tok.pk, getattr(user, "pk", None))
    # RFC 7009: respond 200 even on unknown tokens to avoid token enumeration.
    return HttpResponse(status=200)
