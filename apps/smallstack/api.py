"""Lightweight REST API layer for CRUDView.

Auto-generates JSON endpoints (list, detail, create, update, delete) from
CRUDView configs, plus standalone auth endpoints (login, register, token
refresh, user management).  Also provides schema introspection, OPTIONS
field metadata, FK expansion, aggregation, and CSV/JSON export.

Provides ``api_view`` decorator for building custom (non-CRUD) endpoints
with consistent auth, error handling, and JSON parsing.

No external dependencies beyond Django (tablib for export).
"""

from __future__ import annotations

import functools
import json
import logging
import math
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt

from . import row_versions
from .audit import ADDITION, CHANGE, DELETION, log_write
from .authorization import api_route
from .crud import Action, BulkAction, _apply_admin_filters, _apply_ordering_fields
from .exceptions import FeatureDisabled
from .model_permissions import METHOD_PERMISSION, PermissionGate, passes_gate
from .token_groups import UNDECLARED, LimitedGate, gate_for, gate_refusal, model_refusal

if TYPE_CHECKING:
    from django import forms
    from django.db.models import Model, QuerySet

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# API registry — populated by build_api_urls() for schema introspection
# ---------------------------------------------------------------------------

_api_registry: list[tuple] = []

# Hand-rolled (non-CRUDView) endpoints that opt into the OpenAPI schema.
_custom_api_registry: list[dict] = []


def register_api_path(
    url_name,
    *,
    methods,
    summary,
    subpath="",
    tags=None,
    parameters=None,
    request_body=None,
    responses=None,
):
    """Register a hand-rolled ``@api_view`` endpoint in the OpenAPI schema.

    CRUDView endpoints self-register; custom function views don't. Call this at
    import time (e.g. next to the view) so ``/api/schema/openapi.json`` — and
    Swagger/ReDoc — advertise the endpoint too.

    ``url_name`` is a **parameter-free, reversible** URL name that anchors the
    resource's base path; its mount prefix is resolved at schema-build time, so
    a package need not know where the host mounts it. ``subpath`` is appended to
    that base and may contain ``{param}`` tokens. The rest is standard OpenAPI
    operation metadata (``parameters``, ``request_body``, ``responses``).
    """
    _custom_api_registry.append({
        "url_name": url_name,
        "subpath": subpath,
        "methods": [m.upper() for m in methods],
        "summary": summary,
        "tags": tags or ["Custom"],
        "parameters": parameters or [],
        "request_body": request_body,
        "responses": responses or {"200": {"description": "Success"}},
    })


def _has_write_actions(crud_config) -> bool:
    """Whether the CRUDView exposes create/update/delete."""
    return any(a in crud_config.actions for a in (Action.CREATE, Action.UPDATE, Action.DELETE))


def build_api_urls(crud_config) -> list[URLPattern]:
    """Generate API URL patterns from a CRUDView config."""
    # Safety warning: a public (anonymous) CRUDView with write actions exposes
    # anonymous create/update/delete over the API. (API requests still require
    # authentication via _authenticate_api_request; this flags the writable-
    # while-public combination, which is almost never intended.)
    if not crud_config._resolved_mixins() and _has_write_actions(crud_config):
        import warnings

        warnings.warn(
            f"{crud_config.__name__} is public (no auth mixins) with write actions "
            "and enable_api=True — anonymous writes are exposed; restrict `actions` "
            "to LIST/DETAIL or gate it.",
            stacklevel=2,
        )

    prefix = getattr(settings, "SMALLSTACK_API_PREFIX", "api/")
    url_base = crud_config._get_url_base()
    name_base = url_base.replace("/", "-")

    list_view = _make_api_list_view(crud_config)
    detail_view = _make_api_detail_view(crud_config)

    list_url_name = f"{name_base}-api-list"
    # The path is registered with the bare name, but when the CRUDView is mounted
    # inside a namespaced app include (``app_name`` set, e.g. heartbeat), reverse()
    # needs the namespace prefix. Store the *reversible* name in the registry so the
    # OpenAPI schema/spec resolve it whether or not the host app is namespaced.
    namespace = getattr(crud_config, "namespace", None)
    registry_name = f"{namespace}:{list_url_name}" if namespace else list_url_name
    _api_registry.append((crud_config, registry_name))

    urls = [
        path(f"{prefix}{url_base}/", list_view, name=list_url_name),
        path(
            f"{prefix}{url_base}/<int:pk>/",
            detail_view,
            name=f"{name_base}-api-detail",
        ),
    ]

    # Bulk endpoints (only when bulk_actions configured)
    bulk_actions = getattr(crud_config, "bulk_actions", [])
    if BulkAction.DELETE in bulk_actions:
        urls.append(
            path(
                f"{prefix}{url_base}/bulk-delete/",
                _make_api_bulk_delete_view(crud_config),
                name=f"{name_base}-api-bulk-delete",
            )
        )
    if BulkAction.UPDATE in bulk_actions:
        urls.append(
            path(
                f"{prefix}{url_base}/bulk-update/",
                _make_api_bulk_update_view(crud_config),
                name=f"{name_base}-api-bulk-update",
            )
        )

    return urls


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


def _error(message, status, code=None):
    """Return a consistent error JsonResponse.

    ``code`` is an optional machine-readable slug emitted alongside the prose, so
    a client can branch on the *kind* of failure without matching English (the
    same reason the MCP factory names its refusals). It is additive — the
    ``errors`` shape every existing consumer reads is unchanged.
    """
    from .error_envelope import envelope

    payload: dict[str, Any] = {"errors": {"__all__": [message]}}
    if code:
        payload["code"] = code
    # {"error": {"code", "message"}}: the one envelope (error_envelope.py, OPS25);
    # ``errors`` and the top-level ``code`` stay alongside for existing clients.
    return JsonResponse(envelope(payload, status), status=status)


# Public alias
api_error = _error


def _lockout_response(request):
    """Return a JSON 403 for axes lockout with Retry-After header."""
    from axes.helpers import get_cool_off

    cooloff = get_cool_off()
    retry_seconds = int(cooloff.total_seconds()) if cooloff else 900
    resp = JsonResponse(
        {
            "errors": {
                "__all__": [
                    "Too many failed login attempts. Please try again later."
                ]
            },
            "retry_after_seconds": retry_seconds,
            "code": "rate_limited",
        },
        status=403,
    )
    resp["Retry-After"] = str(retry_seconds)
    return resp


# ---------------------------------------------------------------------------
# @api_view decorator — for custom (non-CRUD) endpoints
# ---------------------------------------------------------------------------


def _permission_names(permission: Any) -> str:
    return permission if isinstance(permission, str) else ", ".join(permission or ())


def api_view(
    methods=None,
    require_auth=True,
    require_staff=False,
    require_auth_token=False,
    permission: PermissionGate | None = None,
    limited_gate: LimitedGate | None = None,
):
    """Decorator for custom API endpoints with consistent auth/error handling.

    Handles csrf exemption, method checking, Bearer/session authentication,
    JSON body parsing, and response wrapping so you only write business logic.

    The decorated function receives ``request`` (with ``request.json`` set to
    the parsed body dict for non-GET requests, or ``None``).  Return values
    are automatically wrapped:

    * ``dict``                → ``JsonResponse(data, status=200)``
    * ``(dict, int)``         → ``JsonResponse(data, status=int)``
    * ``HttpResponse``/etc.   → passed through unchanged

    Use ``api_error(message, status)`` for error responses that match the
    standard ``{"errors": {"__all__": [message]}}`` envelope.

    Example::

        from apps.smallstack.api import api_view, api_error

        @api_view(methods=["POST"], require_staff=True)
        def run_sync(request):
            if not request.json.get("target"):
                return api_error("target is required", 400)
            count = sync_external_system(request.json["target"])
            return {"synced": count}

        # urls.py
        urlpatterns = [path("api/sync/", run_sync, name="api-sync")]
    """
    if permission is not None and not require_auth:
        raise ValueError("@api_view: permission= needs require_auth=True; an anonymous caller holds none")
    if limited_gate is not None and not require_auth:
        raise ValueError("@api_view: limited_gate= needs require_auth=True; it is asked of a token")
    if methods is None:
        methods = ["GET"]
    methods_upper = [m.upper() for m in methods]

    def decorator(fn):
        @api_route
        @csrf_exempt
        @functools.wraps(fn)
        def wrapper(request, *args, **kwargs):
            # OPTIONS — return allowed methods
            if request.method == "OPTIONS":
                resp = JsonResponse({"methods": methods_upper})
                resp["Allow"] = ", ".join(methods_upper + ["OPTIONS"])
                return resp

            if request.method not in methods_upper:
                return _error("Method not allowed", 405)

            # Authentication
            if require_auth:
                user, err = _authenticate_api_request(
                    request, checks_permissions=permission is not None, limited_gate=limited_gate
                )
                if err:
                    return err
                if require_auth_token:
                    token_err = _require_auth_token(request)
                    if token_err:
                        return token_err
                if require_staff and not request.user.is_staff:
                    return _error("Staff access required", 403)
                if not passes_gate(permission, request, owner=fn.__name__):
                    needs = "" if callable(permission) else f": {_permission_names(permission)}"
                    return _error(f"You don't have the permission this needs{needs}", 403, code="permission_denied")

                # A read-only token must not write, on ANY endpoint. CRUDView
                # endpoints have always enforced this via
                # _check_api_permissions, but that is only reached from the
                # generated views — so every hand-rolled @api_view write
                # endpoint was exempt unless its author happened to write the
                # check themselves. apps/runbook/api.py did (a private
                # _require_write duplicating this rule); anything else did not,
                # and a new endpoint had no way to know it needed to.
                #
                # Enforcing it here makes the rule structural rather than
                # remembered, and matches what the MCP channel already does
                # (apps/mcp/auth.py gates on access_level). Login tokens carry
                # access_level="" and are unaffected; only tokens explicitly
                # minted read-only change behaviour, which is the intent of
                # minting them.
                token = getattr(request, "_api_token", None)
                if (
                    token
                    and getattr(token, "access_level", "") == "readonly"
                    and request.method not in ("GET", "HEAD", "OPTIONS")
                ):
                    return _error("Token is read-only", 403)

            # Parse JSON body for write methods. Multipart and form-encoded
            # bodies are Django's domain (request.POST / request.FILES) —
            # force-parsing them as JSON turned every file-upload endpoint
            # into a 400 "Invalid JSON".
            content_type = (request.content_type or "").lower()
            body_is_form = content_type.startswith(
                ("multipart/form-data", "application/x-www-form-urlencoded")
            )
            if request.method not in ("GET", "HEAD") and not body_is_form and request.body:
                request.json, err = _load_json_body(request, require_object=False)
                if err:
                    return err
            else:
                request.json = None

            # Call the view function. Http404 — which `get_object_or_404` is the
            # obvious way to raise, and which several hand-rolled endpoints do —
            # used to escape into Django's HTML 404 handler, so a JSON client
            # doing `await res.json()` threw a syntax error instead of seeing
            # "not found". Translate it into the standard envelope here so every
            # @api_view endpoint gets it, present and future.
            # PermissionDenied and FeatureDisabled get the same treatment for the
            # same reason: `check_object_permission` and a feature's master
            # switch are both raised from code an endpoint *calls*, often in
            # another app, so translating them per-endpoint does not scale and
            # leaves the uncaught case as a 500.
            try:
                result = fn(request, *args, **kwargs)
            except Http404 as exc:
                return _error(str(exc) or "Not found", 404, code="not_found")
            except PermissionDenied as exc:
                return _error(str(exc) or "Permission denied", 403, code="permission_denied")
            except FeatureDisabled as exc:
                # The subclass's own `code` — declared on FeatureDisabled and,
                # until now, read by nothing, while its docstring promised it
                # reached the envelope.
                return _error(
                    str(exc) or "This feature is disabled",
                    503,
                    code=getattr(exc, "code", None) or "feature_disabled",
                )

            # Auto-wrap return values
            if isinstance(result, dict):
                return JsonResponse(result)
            if isinstance(result, (list, tuple)) and len(result) == 2:
                data, status = result
                if isinstance(data, dict) and isinstance(status, int):
                    return JsonResponse(data, status=status)
            # HttpResponse, JsonResponse, etc. — pass through
            return result

        wrapper._api_view = True
        wrapper._api_methods = methods_upper
        # What it asks of a limited token, readable by a check that walks the routes.
        setattr(wrapper, "token_declaration", permission if permission is not None else limited_gate)
        return wrapper

    return decorator


def _token_from_authorization(auth_header: str) -> str | None:
    """The API token carried by an ``Authorization`` header, or ``None``.

    Two schemes carry a token:

    * ``Bearer <token>`` — scripts, agents, Swagger's Authorize button.
    * ``Basic base64(<anything>:<token>)`` — what a calendar app, a feed
      reader or ``curl -u`` sends when a URL asks for a username and password.
      Those clients cannot set a custom header, so the API token goes in the
      password slot and the username is ignored (a token is not a user's
      password, and a user's password is never accepted here). A Basic header
      with an empty password but a token-shaped username is also accepted,
      for apps that insist on filling only one field.

    The scheme is case-insensitive (RFC 7235 §2.1, ``authorization.py``).
    Any other scheme, or an undecodable Basic value, is ``None`` — the caller
    then falls through to session auth, exactly as before.
    """
    from .authorization import parse_authorization

    scheme, credentials = parse_authorization(auth_header)
    if scheme == "bearer":
        return credentials or None
    if scheme == "basic":
        import base64
        import binascii

        try:
            decoded = base64.b64decode(credentials, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
        username, sep, password = decoded.partition(":")
        if sep and password.strip():
            return password.strip()
        return username.strip() or None
    return None


def authorization_authenticates(request: HttpRequest) -> bool:
    """Whether *request*'s ``Authorization`` header holds a live API token, read
    exactly as :func:`authenticate_api_request` reads it (``Bearer`` or
    ``Basic``, any case), without counting a use of the token.

    View-as asks this, on an API route only: a request a token authenticates is
    answered as the token's owner and steps out of the session's view; a junk,
    revoked or expired one stays in it (evaluation 56, G6-5).
    """
    raw_key = _token_from_authorization(request.META.get("HTTP_AUTHORIZATION", ""))
    if raw_key is None:
        return False
    import hashlib

    from .models import APIToken

    if len(raw_key) < APIToken.PREFIX_LENGTH:
        return False
    token = (
        APIToken.objects.select_related("user")
        .filter(prefix=raw_key[: APIToken.PREFIX_LENGTH], hashed_key=hashlib.sha256(raw_key.encode()).hexdigest())
        .first()
    )
    if token is None or token.rejection_reason() is not None:
        return False
    if token.group_limited:
        # As APIToken.authenticate: a limited token can't be held to its groups
        # (and is refused everywhere) without the mixin on the User model.
        from .token_groups import TokenLimitedUserMixin

        return isinstance(token.user, TokenLimitedUserMixin)
    return True


def _rate_limited(request: HttpRequest, token: Any) -> JsonResponse | None:
    """Count this call against ``token``'s rate limit (rate_limits.py); a 429
    with ``Retry-After`` when it's over, else None. Once per request, however
    many times the view authenticates."""
    if getattr(request, "_rate_limit_counted", False):
        return None
    setattr(request, "_rate_limit_counted", True)
    from . import rate_limits

    decision = rate_limits.hit(token, write=request.method not in ("GET", "HEAD", "OPTIONS"))
    rate_limits.remember(request, decision)  # its X-RateLimit-* headers go on whatever the view answers
    if decision.allowed:
        return None
    response = _error(decision.message, 429, code="rate_limited")
    response["Retry-After"] = str(decision.retry_after)
    response["X-RateLimit-Limit"] = str(decision.limit)
    response["X-RateLimit-Remaining"] = "0"
    response["X-RateLimit-Reset"] = str(decision.reset_at)
    return response


def authenticate_api_request(
    request: HttpRequest,
    *,
    check_csrf: bool = True,
    checks_permissions: bool = False,
    limited_gate: LimitedGate | None = None,
) -> tuple[Any, JsonResponse | None]:
    """Authenticate via an API token (``Bearer`` or ``Basic``) or the existing
    session. API views only — public for apps writing their own JSON views
    (dashboards, calendar, datasets); returns ``(user, None)`` or ``(None,
    401 response)``.

    The user slot is the swappable ``AUTH_USER_MODEL`` instance (``Any``) when
    the second element is ``None``; ``None`` otherwise.

    A group-limited token (token_groups.py) gets a 403 unless the view passes
    ``checks_permissions=True``: its promise that it asks ``user.has_perm`` for
    everything it serves, not only ``is_staff``. Or it passes ``limited_gate``
    (``token_groups.needs("blog.add_post")``, or one per HTTP method), asked
    here of limited tokens only.
    """
    from .authorization import TOKEN_SCHEMES, parse_authorization

    auth_header = request.META.get("HTTP_AUTHORIZATION", "")
    raw_key = _token_from_authorization(auth_header)

    if raw_key is not None or parse_authorization(auth_header)[0] in TOKEN_SCHEMES:
        from .models import APIToken

        user, token = APIToken.authenticate(raw_key or "", allow_group_limited=True)
        if user is None:
            # Distinguish "credential was real but is now invalid" from
            # "credential is wrong" so CI logs and human debuggers see
            # the failure mode immediately. Round-2 audit §4.6.
            if token is not None:
                reason = token.rejection_reason()
                if reason == APIToken.REJECT_REVOKED:
                    return None, _error("Token revoked", 401)
                if reason == APIToken.REJECT_EXPIRED:
                    expired_at = token.expires_at.isoformat() if token.expires_at else ""
                    return None, _error(f"Token expired at {expired_at}", 401)
                if reason == APIToken.REJECT_USER_INACTIVE:
                    # Offboarding (is_active=False) invalidates every token the
                    # account holds, even un-revoked ones.
                    return None, _error("Account is deactivated", 401)
                if reason is None and token.group_limited:
                    # Usable, but its limit can't be applied: the project's User
                    # model lacks TokenLimitedUserMixin (T4-3).
                    from .token_groups import NO_MIXIN

                    return None, _error(NO_MIXIN, 401, code="token_limited")
                # Found but rejected for some other reason — treat as inactive.
                return None, _error("Token inactive", 401)
            return None, _error("Invalid token", 401)
        request.user = user
        # Dynamic attributes read back downstream (audit log, throttling).
        setattr(request, "_api_token", token)
        setattr(request, "_api_token_auth", True)
        refused = _rate_limited(request, token)
        if refused is not None:
            return None, refused
        if token is not None and token.group_limited:
            gate = gate_for(limited_gate, request.method)
            refusal = gate_refusal(gate, user) if gate is not None else None
            if refusal:
                return None, _error(refusal, 403, code="permission_denied")
            if gate is None and not checks_permissions:
                return None, _error(UNDECLARED, 403, code="token_limited")
        return user, None

    # No token header — use existing session auth. A session is ambient: a
    # page on another site can make the browser send it. So a write on a
    # session must carry the CSRF token, as a form post does (the routes are
    # csrf_exempt for token callers, which a cross-site page can't forge).
    # ``check_csrf=False`` is for dry runs only (a preview that never saves).
    if request.user.is_authenticated:
        if check_csrf and request.method not in ("GET", "HEAD", "OPTIONS", "TRACE"):
            from django.middleware.csrf import CsrfViewMiddleware

            class _Check(CsrfViewMiddleware):
                reason = ""

                def _reject(self, request: HttpRequest, reason: str) -> HttpResponse:  # type: ignore[override]
                    self.reason = reason  # say which check failed (G3-5)
                    return HttpResponse(status=403)

            check = _Check(lambda r: None)  # type: ignore[arg-type,return-value]
            if check.process_view(request, None, (), {}) is not None:  # type: ignore[arg-type]
                return None, _error(
                    f"CSRF check failed: {check.reason.rstrip('.')}. With session auth, send the X-CSRFToken header "
                    "(the csrftoken cookie) from a trusted origin; scripts and other sites should use an API token.",
                    403,
                )
        return request.user, None

    return None, _error("Authentication required", 401)


# ---------------------------------------------------------------------------
# Permission checking
# ---------------------------------------------------------------------------


_authenticate_api_request = authenticate_api_request  # the name this module uses


def _check_api_permissions(request, crud_config, method="GET"):
    """Translate CRUDView mixins to API responses (JSON, not redirects)."""
    from apps.smallstack.mixins import StaffRequiredMixin

    for mixin in crud_config._resolved_mixins():
        if issubclass(mixin, StaffRequiredMixin) or mixin.__name__ == "StaffRequiredMixin":
            if not request.user.is_staff:
                return _error("Staff access required", 403)

    # A mixin that narrows access past staff gates the page, but this layer
    # can't run it: refuse rather than serve what the page refuses.
    refusal = crud_config.off_page_refusal()
    if refusal:
        return _error(refusal, 403)
    if not crud_config.passes_required_permission(request):
        return _error(f"You don't have {crud_config.missing_permission(request)}", 403)

    # Django model permissions, when the view opts in: the method names the
    # action (GET view, POST add, PUT/PATCH change, DELETE delete).
    needed = METHOD_PERMISSION.get((method or "GET").upper(), "view")
    # A group-limited token hears that it's the token, and which permission
    # (asked first: has_model_permission refuses it too, in account words).
    # Then again whatever a has_model_permission override decides for everyone.
    limited = model_refusal(request.user, crud_config._model(), needed)
    if limited:
        return _error(limited, 403, code="permission_denied")
    if not crud_config.has_model_permission(request, needed):
        return _error(f"You need the {needed} permission on this model", 403)

    # Enforce read-only regardless of token_type. OAuth tokens minted with
    # scope=read carry token_type="oauth", access_level="readonly" — they must
    # be blocked from writes here exactly as the MCP channel blocks them
    # (apps/mcp/auth.py gates on access_level, not token_type). Gating on
    # token_type="manual" let a read-scoped OAuth bearer POST/PUT/DELETE on the
    # REST surface. Login tokens carry access_level="" and stay unaffected.
    token = getattr(request, "_api_token", None)
    if token and token.access_level == "readonly" and method not in ("GET", "HEAD", "OPTIONS"):
        return _error("Token is read-only", 403)
    return None


def _require_auth_token(request, action: str | None = None, target: Any = None):
    """Check that the request may use the ``/api/auth/`` account endpoints.

    The token must be a manual one with ``access_level='auth'``, and its owner
    must be able to do the same thing on the User Manager: an active staff
    account (or a superuser), holding the user model's ``action`` permission
    (``view`` to read, ``add`` / ``change`` / ``delete`` to write). Only a superuser may act
    on a superuser ``target``. A token's level is a label chosen when it is
    minted; what it may do is still bounded by the account that holds it.
    """
    token = getattr(request, "_api_token", None)
    if not token or token.token_type != "manual" or token.access_level != "auth":
        return _error("Auth-level token required", 403)
    owner = token.user
    if not (owner.is_active and (owner.is_staff or owner.is_superuser)):
        return _error("The token's owner is not staff; the account endpoints need a staff account", 403)
    if action is not None:
        from django.contrib.auth import get_user_model

        opts = get_user_model()._meta
        perm = f"{opts.app_label}.{action}_{opts.model_name}"
        if not owner.has_perm(perm):
            return _error(f"The token's owner lacks {perm}", 403)
    if target is not None and getattr(target, "is_superuser", False) and not owner.is_superuser:
        return _error("Only a superuser may change a superuser's account", 403)
    return None


def _require_sign_in_rule(request, target: Any):
    """Refuse (403, with the reason) a change to ``target``'s password, email
    or username unless the token's owner holds every permission ``target``
    holds: whoever controls the sign-in acts as the account. Asked after
    :func:`_require_auth_token`, so the owner is known to be staff."""
    from apps.access.services import sign_in_refusal

    refusal = sign_in_refusal(request._api_token.user, target)
    return _error(refusal, 403) if refusal else None


# ---------------------------------------------------------------------------
# JSON body parsing
# ---------------------------------------------------------------------------


def _load_json_body(request, *, require_object: bool = True):
    """Parse the request body as JSON.

    Returns ``(data, None)`` on success or ``(None, error)`` where ``error`` is a
    standard 400 "Invalid JSON" :class:`JsonResponse`. When ``require_object`` is
    True (the default) a body that parses to something other than a JSON object
    is also rejected, so callers can safely ``.get()`` the result. Custom
    endpoints that accept arrays/scalars pass ``require_object=False``.
    """
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return None, _error("Invalid JSON", 400)
    if require_object and not isinstance(data, dict):
        return None, _error("Invalid JSON", 400)
    return data, None


# ---------------------------------------------------------------------------
# Pagination helpers
# ---------------------------------------------------------------------------

# Named page values accepted by ?page=
_PAGE_ALIASES: dict[str, str] = {"first": "first", "last": "last", "next": "next", "prev": "prev", "previous": "prev"}


def _resolve_page(raw: str, total_pages: int, current: int | None = None) -> int:
    """Resolve a page parameter to a 1-based page number.

    Accepts numeric strings ("1", "3") and named aliases:
      - "first" → 1
      - "last"  → total_pages
      - "next"  → current + 1 (clamped to total_pages)
      - "prev" / "previous" → current - 1 (clamped to 1)

    Out-of-range numeric values are clamped to [1, total_pages].
    Invalid strings fall back to page 1.
    """
    key = raw.strip().lower()
    alias = _PAGE_ALIASES.get(key)

    if alias == "first":
        return 1
    if alias == "last":
        return total_pages
    if alias == "next":
        base = current if current is not None else 1
        return min(base + 1, total_pages)
    if alias == "prev":
        base = current if current is not None else 1
        return max(base - 1, 1)

    # Numeric — clamp to valid range
    try:
        page = int(raw)
    except (ValueError, TypeError):
        return 1
    return max(1, min(page, total_pages))


_MAX_PAGE_SIZE: int = 1000
_DEFAULT_PAGE_SIZE: int = 25


def _page_size_param(request: HttpRequest, filter_fields=()) -> str:
    """The requested page size: ``?page_size=``, or ``?limit=`` as its alias
    (the MCP ``list_*`` tools' name for it, evaluation 56 H1-8) unless ``limit``
    is one of the list's own filter fields."""
    raw = request.GET.get("page_size", "").strip()
    if not raw and "limit" not in filter_fields:
        raw = request.GET.get("limit", "").strip()
    return raw


def _paginate(request: HttpRequest, qs, page_size: int = _DEFAULT_PAGE_SIZE, filter_fields=()) -> tuple[list, dict]:
    """Paginate a queryset and return (items, page_meta).

    Respects ?page= and ?page_size= (alias ?limit=) query params.  Preserves
    all existing query parameters in next/previous URLs so filters aren't lost.
    """
    from urllib.parse import urlencode

    raw_page_size = _page_size_param(request, filter_fields)
    if raw_page_size:
        try:
            page_size = max(1, min(int(raw_page_size), _MAX_PAGE_SIZE))
        except (ValueError, TypeError):
            pass

    # A tied order (Meta.ordering by name, ?ordering=status) pages unstably on
    # Postgres: rows repeat across pages and others never show (P1-7).
    from .pagination import total_order

    qs = total_order(qs)
    total: int = qs.count()
    total_pages: int = max(1, math.ceil(total / page_size))
    page_num: int = _resolve_page(request.GET.get("page", "1"), total_pages)
    start: int = (page_num - 1) * page_size
    items = list(qs[start : start + page_size])

    # Build next/previous URLs preserving all query params
    base_path: str = request.path

    def _page_url(page: int) -> str:
        params = request.GET.copy()
        params["page"] = str(page)
        return f"{base_path}?{urlencode(params, doseq=True)}"

    next_url: str | None = _page_url(page_num + 1) if page_num < total_pages else None
    prev_url: str | None = _page_url(page_num - 1) if page_num > 1 else None

    meta = {
        "count": total,
        "page": page_num,
        "total_pages": total_pages,
        "next": next_url,
        "previous": prev_url,
    }
    return items, meta


# ---------------------------------------------------------------------------
# FK expansion helpers
# ---------------------------------------------------------------------------


def _resolve_expand_fields(request: HttpRequest, crud_config) -> set[str]:
    """Merge api_expand_fields with ?expand= query param."""
    expand: set[str] = set(getattr(crud_config, "api_expand_fields", []))
    param = request.GET.get("expand", "").strip()
    if param:
        expand.update(f.strip() for f in param.split(",") if f.strip())
    return expand


def _apply_select_related(qs, model, expand_fields: set[str]):
    """Add select_related() for FK fields in the expand set to avoid N+1."""
    if not expand_fields:
        return qs
    fk_names: list[str] = []
    for name in expand_fields:
        try:
            field = model._meta.get_field(name)
            if field.is_relation and (field.many_to_one or field.one_to_one):
                fk_names.append(name)
        except Exception:
            pass
    if fk_names:
        qs = qs.select_related(*fk_names)
    return qs


def _resolve_only_fields(model, list_fields, extra_fields, expand_fields=None) -> list[str] | None:
    """Return the concrete column names to pass to ``.only()``, or ``None``.

    The list serializer reads ``list_fields`` + ``api_extra_fields`` off each
    row, so restricting the SELECT to just those columns cuts column transfer
    and instance hydration on wide tables.

    Returns ``None`` (meaning: don't restrict, load every column) the moment any
    requested name is *not* a concrete local DB field — a property, annotation,
    reverse relation, or m2m. Such a name might compute its value from columns
    outside the restricted set, and ``.only()`` would then turn each access into
    a deferred per-row query (an N+1) — the opposite of the intended win. The
    optimization only kicks in when it is provably safe; otherwise the endpoint
    behaves exactly as before. The pk is always loaded by Django regardless.
    """
    # Expanded FKs must be in the .only() set as well. `.only()` defers every
    # column it isn't given, and asking Django to both defer a field and
    # traverse it with select_related() is a hard error:
    #
    #   FieldError: Field Issue.post cannot be both deferred and traversed
    #               using select_related at the same time.
    #
    # So a CRUDView listing an FK in `api_expand_fields` that is absent from
    # `list_fields` returned a 500 on its list endpoint with no client input at
    # all — and `?expand=<any fk not in list_fields>` let any caller trigger the
    # same thing on demand.
    names = list(list_fields) + list(extra_fields or []) + list(expand_fields or [])
    if not names:
        return None
    seen: set[str] = set()
    only: list[str] = []
    for name in names:
        if name in seen:
            continue
        try:
            field = model._meta.get_field(name)
        except Exception:
            return None  # property / annotation / unknown — bail to full load
        if not getattr(field, "concrete", False) or getattr(field, "many_to_many", False):
            return None  # reverse relation or m2m — bail to full load
        seen.add(name)
        only.append(name)
    return only


# ---------------------------------------------------------------------------
# Smart filter field spec builder
# ---------------------------------------------------------------------------

_DATE_LOOKUPS: list[str] = ["exact", "gte", "lte", "gt", "lt"]


def _build_filter_fields_spec(model, filter_fields: list[str]) -> dict[str, list[str]] | list[str]:
    """Convert a flat filter_fields list to a dict with smart lookups.

    Date and DateTime fields automatically get range lookups (gte, lte, gt, lt)
    in addition to exact match. Other fields keep exact match only. A name
    that is not a model field is left out: only the CRUDView's own
    ``apply_filter`` can serve it (``?dashboard=`` on the components list),
    and the FilterSet would refuse a Meta.fields entry it can't resolve.
    """
    from django.db import models as django_models

    spec: dict[str, list[str]] = {}
    has_dates = False
    for name in filter_fields:
        try:
            field = model._meta.get_field(name)
        except Exception:
            continue
        if isinstance(field, (django_models.DateField, django_models.DateTimeField)):
            spec[name] = _DATE_LOOKUPS
            has_dates = True
        else:
            spec[name] = ["exact"]
    # Only return dict if we found date fields; otherwise keep list for simplicity
    return spec if has_dates else list(spec)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

_AGG_OPS: set[str] = {"sum", "avg", "min", "max"}


def _compute_aggregations(request: HttpRequest, qs, crud_config) -> tuple[dict, JsonResponse | None]:
    """Process aggregation query params and return (extra_data, error_or_none).

    Supported params:
        ?count_by=<field>       — group counts (field must be in filter_fields)
        ?sum=<field>            — sum (field must be in api_aggregate_fields)
        ?avg=<field>            — average
        ?min=<field>            — minimum
        ?max=<field>            — maximum

    Multiple aggregate ops can be combined. Returns dict of extra keys to merge
    into the response, or a 400 JsonResponse on validation error.
    """
    from django.db.models import Avg, Count, Max, Min, Sum

    extra: dict = {}
    filter_fields = set(crud_config._resolve_filter_fields())
    agg_fields = set(getattr(crud_config, "api_aggregate_fields", []))

    # count_by
    count_by = request.GET.get("count_by", "").strip()
    if count_by:
        if count_by not in filter_fields:
            return {}, _error(f"count_by field '{count_by}' not in filter_fields", 400)
        rows = qs.values(count_by).annotate(_count=Count("pk")).order_by(count_by)  # any key name
        extra["counts"] = {
            str(row[count_by]).lower() if isinstance(row[count_by], bool) else str(row[count_by]): row["_count"]
            for row in rows
        }

    # sum / avg / min / max
    agg_funcs = {"sum": Sum, "avg": Avg, "min": Min, "max": Max}
    agg_kwargs: dict = {}
    for op in _AGG_OPS:
        field_name = request.GET.get(op, "").strip()
        if not field_name:
            continue
        if field_name not in agg_fields:
            return {}, _error(f"{op} field '{field_name}' not in api_aggregate_fields", 400)
        agg_kwargs[f"{op}_{field_name}"] = agg_funcs[op](field_name)

    if agg_kwargs:
        result = qs.aggregate(**agg_kwargs)
        for key, val in result.items():
            extra[key] = round(val, 2) if isinstance(val, float) else val

    return extra, None


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def _shown(crud_config, request, data: dict) -> dict:
    """*data* as *request*'s user may see it: a CRUDView's ``api_row_for(request,
    data)`` hook may hide what that person can't read (a dashboard's cards over
    data they have no access to). Output only; never what is saved."""
    hook = getattr(crud_config, "api_row_for", None)
    return hook(request, data) if hook is not None else data


def _serialize(
    obj,
    fields: list[str],
    extra_fields: list[str] | None = None,
    expand_fields: set[str] | None = None,
) -> dict:
    """Serialize a model instance to a dict of **JSON-primitive** values.

    When *expand_fields* is provided, FK fields in that set are serialized as
    ``{"id": pk, "name": str(related_obj)}`` instead of a bare integer PK.
    Nullable FKs still serialize as ``null``.

    Every value must be something plain ``json.dumps`` accepts, not merely
    something ``JsonResponse`` accepts. The two are different, and the gap was a
    silent data-loss bug: ``JsonResponse`` encodes with ``DjangoJSONEncoder``
    (which handles UUID, Decimal, date), while ``apps/webhooks`` stores the same
    dict in a ``JSONField`` that has no ``encoder=`` and therefore uses plain
    ``json.dumps``. So a ``UUIDField`` in a CRUDView's ``detail_fields``
    serialized fine over REST and blew up on the webhook write — inside the
    caller's ``atomic()`` block, which rolled the caller's INSERT back while
    ``fan_out``'s bare ``except`` hid the cause. ``service.create_post`` returned
    a Post with a pk and left no row in the database.

    Keep this function's output JSON-primitive and both consumers are safe.
    """
    import datetime
    from decimal import Decimal
    from uuid import UUID

    from django.db.models import Manager
    from django.db.models.fields.files import FieldFile

    data: dict = {"id": obj.pk}
    all_fields = list(fields) + list(extra_fields or [])
    for f in all_fields:
        val: Any = getattr(obj, f, None)
        if isinstance(val, Manager):
            # A reverse or generic relation that ended up in the default fields.
            # It has no value to give, and str() on it is a Python repr.
            continue
        if isinstance(val, FieldFile):
            # A File/ImageField is not JSON-serializable, and JsonResponse has no
            # `default=` fallback — so any CRUDView carrying one in `fields` or
            # `detail_fields` used to raise TypeError *after* the row had been
            # written, returning 500 on a committed create. A client retrying on
            # 5xx then duplicated the row on every attempt.
            #
            # Emit the URL (what a caller can actually use) or None when empty,
            # matching the public blog API's `cover` convention in
            # apps/blog/public_views.py. The MCP channel appeared unaffected only
            # because apps/mcp/views.py dumps with `default=str`, which quietly
            # rendered a *populated* file as "" — so this fixes a silent wrong
            # value there as well as the 500 here.
            if not val:
                val = None
            else:
                try:
                    val = val.url
                except (ValueError, NotImplementedError):
                    # No MEDIA_URL, or a storage backend without URL support.
                    val = val.name
        elif hasattr(val, "model") and hasattr(val, "values_list") and not isinstance(val, (list, tuple)):
            # A many-to-many (a related manager): the related rows' primary keys.
            # The manager itself isn't JSON, and a CRUDView whose detail fields are
            # the model's own hit it as soon as the model gained an M2M.
            val = list(val.values_list("pk", flat=True))
        elif isinstance(val, UUID):
            # A UUIDField. DjangoJSONEncoder would stringify this for REST, so
            # the wire format is unchanged — but plain json.dumps will not, and
            # that is what the webhook JSONField uses. See the docstring.
            val = str(val)
        elif isinstance(val, Decimal):
            # Same asymmetry: DjangoJSONEncoder emits a JSON string for Decimal.
            # Match it rather than emitting a float, so money does not silently
            # acquire binary rounding on its way out.
            val = str(val)
        elif isinstance(val, datetime.timedelta):
            # DurationField. DjangoJSONEncoder uses an ISO-8601 duration; plain
            # json.dumps refuses. str() is the documented Django repr.
            val = str(val)
        elif hasattr(val, "isoformat"):
            val = val.isoformat()
        elif hasattr(val, "pk"):
            if expand_fields and f in expand_fields:
                val = {"id": val.pk, "name": str(val)}
            else:
                val = val.pk
        elif isinstance(val, bool):
            val = val  # keep as bool for JSON
        data[f] = val
    return data


# ---------------------------------------------------------------------------
# Schema introspection
# ---------------------------------------------------------------------------


def _get_methods_from_actions(crud_config) -> list[str]:
    """Derive HTTP methods from CRUDView actions."""
    methods = set()
    for action in crud_config.actions:
        if action == Action.LIST:
            methods.add("GET")
        elif action == Action.CREATE:
            methods.add("POST")
        elif action == Action.DETAIL:
            methods.add("GET")
        elif action == Action.UPDATE:
            methods.update(("PUT", "PATCH"))
        elif action == Action.DELETE:
            methods.add("DELETE")
    return sorted(methods)


def _build_endpoint_schema(crud_config, list_url_name: str) -> dict:
    """Build schema dict for a single registered CRUDView."""
    from django.urls import reverse

    return {
        "url": reverse(list_url_name),
        "model": crud_config.model.__name__,
        "methods": _get_methods_from_actions(crud_config),
        "fields": crud_config.fields,
        "list_fields": crud_config._get_list_fields(),
        "detail_fields": crud_config._get_detail_fields() or crud_config.fields,
        "search_fields": crud_config._resolve_search_fields(),
        "filter_fields": crud_config._resolve_filter_fields(),
        "expand_fields": list(getattr(crud_config, "api_expand_fields", [])),
        "aggregate_fields": list(getattr(crud_config, "api_aggregate_fields", [])),
        "extra_fields": list(getattr(crud_config, "api_extra_fields", [])),
        "export_formats": crud_config._resolve_export_formats(),
        "ordering_fields": sorted(
            set(crud_config._get_list_fields()) | set(getattr(crud_config, "api_extra_fields", []))
        ),
    }


@api_route
@csrf_exempt
def api_schema(request: HttpRequest) -> JsonResponse:
    """Return schema of all registered API endpoints.

    GET /api/schema/
    No authentication required.
    """
    if request.method != "GET":
        return _error("Method not allowed", 405)

    endpoints = [_build_endpoint_schema(cfg, name) for cfg, name in _api_registry]
    auth = {
        "login": "/api/auth/token/",
        "logout": "/api/auth/logout/",
        "register": "/api/auth/register/",
        "me": "/api/auth/me/",
        "password": "/api/auth/password/",
        "password_requirements": "/api/auth/password-requirements/",
        "users": "/api/auth/users/",
        "token_refresh": "/api/auth/token/refresh/",
    }
    return JsonResponse({"endpoints": endpoints, "auth": auth})


# ---------------------------------------------------------------------------
# OPTIONS field metadata
# ---------------------------------------------------------------------------


def _field_to_schema(name: str, form_field: forms.Field, model: type[Model]) -> dict:
    """Map a Django form field to a type/constraints dict."""
    from django import forms

    info: dict = {"required": form_field.required}

    # Determine type
    widget = form_field.widget
    if isinstance(form_field, forms.ModelChoiceField):
        info["type"] = "fk"
        if form_field.queryset is not None:
            info["related_model"] = form_field.queryset.model.__name__
    elif isinstance(form_field, forms.MultipleChoiceField):
        # A subclass of ChoiceField, so it must be matched first. The wire value
        # is a LIST of choice keys — advertised as such so a schema-strict
        # client (MCP, OpenAPI codegen) sends an array, not one string.
        info["type"] = "multichoice"
        choices = cast("list[tuple[Any, Any]]", form_field.choices)
        info["choices"] = [[v, str(label)] for v, label in choices if v != ""]
    elif isinstance(form_field, forms.TypedChoiceField) or isinstance(form_field, forms.ChoiceField):
        info["type"] = "choice"
        # .choices is a normalized list of pairs at runtime; the stub type is a
        # broad union that isn't statically iterable, so narrow it explicitly.
        choices = cast("list[tuple[Any, Any]]", form_field.choices)
        info["choices"] = [[v, str(label)] for v, label in choices if v != ""]
    elif isinstance(form_field, (forms.FileField, forms.ImageField)):
        info["type"] = "file"
    elif isinstance(form_field, forms.BooleanField):
        info["type"] = "boolean"
    elif isinstance(form_field, forms.DateTimeField):
        info["type"] = "datetime"
    elif isinstance(form_field, forms.DateField):
        info["type"] = "date"
    elif isinstance(form_field, forms.TimeField):
        info["type"] = "time"
    elif isinstance(form_field, forms.DecimalField):
        info["type"] = "decimal"
        if form_field.max_digits is not None:
            info["max_digits"] = form_field.max_digits
        if form_field.decimal_places is not None:
            info["decimal_places"] = form_field.decimal_places
    elif isinstance(form_field, forms.FloatField):
        info["type"] = "float"
    elif isinstance(form_field, forms.IntegerField):
        info["type"] = "integer"
        if form_field.min_value is not None:
            info["min_value"] = form_field.min_value
        if form_field.max_value is not None:
            info["max_value"] = form_field.max_value
    elif isinstance(form_field, forms.EmailField):
        info["type"] = "email"
        if form_field.max_length is not None:
            info["max_length"] = form_field.max_length
    elif isinstance(form_field, forms.URLField):
        info["type"] = "url"
        if form_field.max_length is not None:
            info["max_length"] = form_field.max_length
    elif isinstance(form_field, forms.JSONField):
        # Must precede CharField: forms.JSONField subclasses it (Textarea widget)
        # and would otherwise report "text".
        info["type"] = "json"
    elif isinstance(form_field, forms.CharField):
        # Check widget for textarea
        if isinstance(widget, forms.Textarea):
            info["type"] = "text"
        else:
            info["type"] = "string"
        if form_field.max_length is not None:
            info["max_length"] = form_field.max_length
    else:
        info["type"] = "string"

    return info


def _model_field_type(model: type[Model], field_name: str) -> str:
    """Derive a schema type from a model field for read-only extra fields."""
    from django.db import models as dm

    try:
        field = model._meta.get_field(field_name)
    except Exception:
        return "string"

    if isinstance(field, (dm.DateTimeField,)):
        return "datetime"
    if isinstance(field, (dm.DateField,)):
        return "date"
    if isinstance(field, (dm.TimeField,)):
        return "time"
    if isinstance(field, (dm.BooleanField, dm.NullBooleanField)):
        return "boolean"
    int_types = (
        dm.IntegerField,
        dm.SmallIntegerField,
        dm.BigIntegerField,
        dm.PositiveIntegerField,
        dm.PositiveSmallIntegerField,
    )
    if isinstance(field, int_types):
        return "integer"
    if isinstance(field, (dm.FloatField,)):
        return "float"
    if isinstance(field, (dm.DecimalField,)):
        return "decimal"
    if isinstance(field, (dm.ForeignKey, dm.OneToOneField)):
        return "fk"
    return "string"


def _build_options_response(crud_config, user=None) -> JsonResponse:
    """Build OPTIONS response with field metadata for a CRUDView."""
    from .form_bridge import build_form

    form_class = crud_config.form_class or crud_config._make_form_class()
    # Built with the user for consistency with the write paths, not because
    # anything leaks today: `_field_to_schema` matches ModelChoiceField first
    # and reports it as {"type": "fk", "related_model": <ClassName>} — it never
    # enumerates the queryset, so an unscoped build discloses no rows. Passing
    # the user keeps one construction rule for every scripted surface, so the
    # day someone does emit FK choices here it is already scoped.
    form = build_form(form_class, user=user)

    fields: dict = {}
    for name, form_field in form.fields.items():
        fields[name] = _field_to_schema(name, form_field, crud_config.model)

    # Append api_extra_fields as read-only
    for name in getattr(crud_config, "api_extra_fields", []):
        fields[name] = {
            "type": _model_field_type(crud_config.model, name),
            "required": False,
            "read_only": True,
        }

    methods = _get_methods_from_actions(crud_config)
    ordering_fields = sorted(set(crud_config._get_list_fields()) | set(getattr(crud_config, "api_extra_fields", [])))
    return JsonResponse({"fields": fields, "methods": methods, "ordering_fields": ordering_fields})


# ---------------------------------------------------------------------------
# View factories
# ---------------------------------------------------------------------------


def _make_api_list_view(crud_config):
    """Create a list+create API view for the given CRUDView config."""

    @api_route
    @csrf_exempt
    def api_list_view(request):
        if request.method == "OPTIONS":
            return _build_options_response(crud_config, getattr(request, "user", None))

        user, err = _authenticate_api_request(request, checks_permissions=True)
        if err:
            return err
        perm_err = _check_api_permissions(request, crud_config, method=request.method)
        if perm_err:
            return perm_err

        if request.method == "GET":
            return _api_list(request, crud_config)
        elif request.method == "POST":
            if Action.CREATE not in crud_config.actions:
                return _error("Method not allowed", 405)
            return _api_create(request, crud_config)
        return _error("Method not allowed", 405)

    return api_list_view


def _make_api_detail_view(crud_config):
    """Create a detail+update+delete API view for the given CRUDView config."""

    @api_route
    @csrf_exempt
    def api_detail_view(request, pk):
        if request.method == "OPTIONS":
            return _build_options_response(crud_config, getattr(request, "user", None))

        user, err = _authenticate_api_request(request, checks_permissions=True)
        if err:
            return err
        perm_err = _check_api_permissions(request, crud_config, method=request.method)
        if perm_err:
            return perm_err

        # Tenancy: get_detail_queryset is the single-object read scoper (it
        # defaults to get_list_queryset). Without it a row hidden from
        # GET /api/<base>/ was readable and editable at /api/<base>/<pk>/.
        #.
        qs = crud_config.get_detail_queryset(crud_config._get_queryset(), request)
        expand_fields = _resolve_expand_fields(request, crud_config)
        if expand_fields:
            qs = _apply_select_related(qs, crud_config.model, expand_fields)
        try:
            obj = qs.get(pk=pk)
        except qs.model.DoesNotExist:
            return _error("Not found", 404)
        # Authorization: the second half of the single-object contract. Views that
        # opt out of the read scoper express ownership here instead, and the hook
        # must hold on every surface or it is not a gate. Its PermissionDenied /
        # Http404 become the JSON error envelope here (this view isn't wrapped
        # by api_view, so left alone they would render Django's HTML pages).
        _check = getattr(crud_config, "check_object_permission", None)
        if _check:
            try:
                _check(obj, request)
            except PermissionDenied as exc:
                return _error(str(exc) or "Permission denied", 403)
            except Http404:
                return _error("Not found", 404)

        if request.method == "GET":
            fields = crud_config._get_detail_fields() or crud_config.fields
            data = _serialize(obj, fields, crud_config.api_extra_fields, expand_fields)
            return _with_etag(JsonResponse(_shown(crud_config, request, data)), obj)

        elif request.method in ("PUT", "PATCH"):
            if Action.UPDATE not in crud_config.actions:
                return _error("Method not allowed", 405)
            if not crud_config.can_update(obj, request):
                return _error("Permission denied", 403)
            return _api_update(request, obj, crud_config)

        elif request.method == "DELETE":
            if Action.DELETE not in crud_config.actions:
                return _error("Method not allowed", 405)
            if not crud_config.can_delete(obj, request):
                return _error("Permission denied", 403)
            try:
                crud_config.check_cascade_permission(obj, request)
            except PermissionDenied as exc:
                return _error(str(exc) or "Permission denied", 403)
            from django.db import transaction

            with transaction.atomic():
                try:  # If-Match: delete only the version the caller read
                    row_versions.check(obj, _if_match(request))
                except row_versions.VersionMismatch as exc:
                    return _precondition_failed(exc)
                log_write(request.user, obj, DELETION, "REST API")  # before delete
                crud_config.on_delete(request, obj)
                obj.delete()
            return HttpResponse(status=204)

        return _error("Method not allowed", 405)

    return api_detail_view


# ---------------------------------------------------------------------------
# API handlers
# ---------------------------------------------------------------------------


def _apply_ordering(qs, ordering: str, allowed: set[str]) -> QuerySet:
    """Apply comma-separated ordering fields to a queryset.

    Thin wrapper around the shared ``_apply_ordering_fields`` in crud.py.
    """
    return _apply_ordering_fields(qs, ordering, allowed)


def _search_term(request, filter_fields=()) -> str:
    """The list's search text: ``?q=``, or ``?search=`` as its alias (T2-12) —
    unless ``search`` is one of the list's own filter fields."""
    q = request.GET.get("q", "").strip()
    if not q and "search" not in filter_fields:
        q = request.GET.get("search", "").strip()
    return q


#: Query parameters a client reaches for that this API spells otherwise. Each
#: was silently ignored, so ``?sort=-created_at`` or ``?per_page=5`` answered 200
#: with the default order or page and nothing said (T2-12). Refused with the
#: right name, unless the list has a filter field by that name. (``limit`` isn't
#: here: it is an alias of ``page_size``, as ``search`` is of ``q``.)
_MISSPELT_PARAMS = {
    "sort": "ordering",
    "sort_by": "ordering",
    "sortby": "ordering",
    "order": "ordering",
    "order_by": "ordering",
    "orderby": "ordering",
    "per_page": "page_size",
    "perpage": "page_size",
    "pagesize": "page_size",
    "pageSize": "page_size",
    "page_number": "page",
    "query": "q",
}


def _misspelt_params(request, filter_fields) -> JsonResponse | None:
    """A 400 naming the right parameter for each misspelt one (``_MISSPELT_PARAMS``)."""
    wrong = [
        f"'{name}' (use '{right}')"
        for name, right in _MISSPELT_PARAMS.items()
        if name in request.GET and name not in filter_fields
    ]
    if wrong:
        return _error(f"Unknown query parameter(s): {', '.join(wrong)}.", 400, code="invalid_argument")
    return None


def _apply_list_search(request, qs, search_fields, filter_fields=()):
    """Apply the ``?q=`` (alias ``?search=``) icontains search across
    ``search_fields``; return the (maybe) filtered qs."""
    if not search_fields:
        return qs
    q = _search_term(request, filter_fields)
    if not q:
        return qs

    from django.db.models import Q

    from .crud import split_search_field

    query = Q()
    for entry in search_fields:
        field, lookup = split_search_field(entry)
        query |= Q(**{f"{field}__{lookup}": q})
    return qs.filter(query)


def _apply_list_filter(request, qs, crud_config):
    """Apply django-filter filtering. Return ``(qs, error)``.

    ``error`` is a 400 JsonResponse when a value is invalid — surfacing typos like
    ``?status=garbage`` instead of silently returning every row (round-2 audit §4.5).
    """
    filter_fields = crud_config._resolve_filter_fields()
    filter_class = crud_config._resolve_filter_class()
    if not (filter_fields or filter_class):
        return qs, None

    import django_filters

    # Per-field overrides run first, and the params they consume are withheld
    # from the FilterSet so it cannot re-apply the stored-column meaning on top.
    # The REST list is a *separate* filter path from the HTML one (django-filter
    # vs _apply_list_filters), so the hook has to be honoured in both or
    # ?status=pending means two different things on two surfaces.
    params = request.GET
    consumed: list[str] = []
    for field_name in filter_fields:
        value = params.get(field_name, "").strip()
        if not value:
            continue
        _override = getattr(crud_config, "apply_filter", None)
        overridden = _override(qs, field_name, value, request) if _override else NotImplemented
        if overridden is not NotImplemented:
            qs = overridden
            consumed.append(field_name)
    if consumed:
        params = params.copy()
        for field_name in consumed:
            del params[field_name]

    fs_class = filter_class
    if not fs_class:
        fields_spec = _build_filter_fields_spec(crud_config.model, filter_fields)
        fs_class = type(
            "AutoFilter",
            (django_filters.FilterSet,),
            {"Meta": type("Meta", (), {"model": crud_config.model, "fields": fields_spec})},
        )
    filterset = fs_class(params, queryset=qs)
    if filterset.errors:
        problems = [f"{field}: {', '.join(str(e) for e in errs)}" for field, errs in filterset.errors.items()]
        return None, _error(f"Invalid filter value(s): {'; '.join(problems)}.", 400)
    return filterset.qs, None


def _apply_list_ordering(request, qs, crud_config):
    """Apply ``?ordering=``. Return ``(qs, error)``.

    Unknown fields return a 400 rather than being silently dropped — the API is
    stricter than the HTML list view, whose rendered controls never emit bogus
    values (round-2 audit §4.5).
    """
    ordering = request.GET.get("ordering", "").strip()
    if not ordering:
        return qs, None
    allowed = set(crud_config._get_list_fields()) | set(getattr(crud_config, "api_extra_fields", []))
    requested = [part.strip().lstrip("-") for part in ordering.split(",") if part.strip()]
    invalid = [f for f in requested if f not in allowed]
    if invalid:
        return None, _error(
            f"Invalid ordering field(s): {', '.join(invalid)}. Allowed: {', '.join(sorted(allowed))}.",
            400,
        )
    return _apply_ordering(qs, ordering, allowed), None


def _api_list(request, crud_config):
    """Handle GET on the list endpoint: search → filter → export → order → aggregate → paginate."""
    qs = crud_config._get_queryset()
    qs = crud_config.get_list_queryset(qs, request)

    filter_fields = set(crud_config._resolve_filter_fields())
    misspelt = _misspelt_params(request, filter_fields)
    if misspelt:
        return misspelt
    search_fields = crud_config._resolve_search_fields()
    if not search_fields and _search_term(request, filter_fields):
        # Searching a list that can't be searched answered every row (T2-12).
        return _error(
            "This list has no search: filter by a field instead (OPTIONS lists them).", 400, code="invalid_argument"
        )
    qs = _apply_list_search(request, qs, search_fields, filter_fields)

    qs, err = _apply_list_filter(request, qs, crud_config)
    if err:
        return err
    qs = _apply_admin_filters(qs, request, crud_config)

    # Export runs on the searched + filtered set, before ordering/pagination.
    export_fmt = request.GET.get("format")
    if export_fmt and export_fmt in crud_config._resolve_export_formats():
        return _api_export(qs, crud_config, export_fmt)

    qs, err = _apply_list_ordering(request, qs, crud_config)
    if err:
        return err

    # Aggregation is computed before pagination, on the full filtered queryset.
    agg_extra, agg_err = _compute_aggregations(request, qs, crud_config)
    if agg_err:
        return agg_err

    expand_fields = _resolve_expand_fields(request, crud_config)
    if expand_fields:
        qs = _apply_select_related(qs, crud_config.model, expand_fields)

    fields = crud_config._get_list_fields()

    # Load only the columns the serializer reads. Safe no-op when any field is
    # non-concrete (see _resolve_only_fields). Runs after export/aggregation so
    # those still see the full queryset; count() ignores the column set.
    # `expand_fields` is passed in because a select_related'd FK must not be
    # deferred — Django raises FieldError if it is both.
    only_fields = _resolve_only_fields(
        crud_config.model, fields, crud_config.api_extra_fields, expand_fields
    )
    if only_fields is not None:
        qs = qs.only(*only_fields)

    items, page_meta = _paginate(
        request, qs, page_size=crud_config._resolve_paginate_by() or _DEFAULT_PAGE_SIZE, filter_fields=filter_fields
    )
    results: list[dict] = [
        _shown(crud_config, request, _serialize(obj, fields, crud_config.api_extra_fields, expand_fields))
        for obj in items
    ]

    # agg_extra (sum_*, avg_*, count_by, …) merges last, matching the prior .update() order.
    return JsonResponse({**page_meta, "results": results, **agg_extra})


def _with_ignored(payload: dict, raw: Any, form) -> dict:
    """Name the body keys this write didn't take (read-only, unknown, misspelt,
    or a field the form disables) as ``ignored``, so a 200 isn't read as
    "everything I sent was applied": ``{"archived_at": …}``, ``{"ownr": 3}`` or a
    code-defined schedule's ``description`` (G1-6) used to vanish without a word."""
    if isinstance(raw, dict):
        ignored = sorted(
            k for k in raw if k != "id" and (k not in form.fields or getattr(form.fields[k], "disabled", False))
        )
        if ignored:
            return {**payload, "ignored": ignored}
    return payload


def _api_create(request, crud_config):
    """Handle POST on list endpoint: create a new object."""
    from .form_bridge import build_form, merge_form_payload

    raw, err = _load_json_body(request)
    if err:
        return err

    form_class = crud_config.form_class or crud_config._make_form_class()
    # Native JSON values pass straight through (JSONField arrays/objects stay
    # native); omitted fields fall back to model defaults, mirroring .create().
    # `user=` goes in so a form that scopes its own ModelChoiceField querysets
    # does so here too. On a create the form is the ONLY authorization gate —
    # there is no object for check_object_permission, and get_list_queryset
    # scopes reads — so building it without the user was a cross-tenant write.
    form = build_form(
        form_class,
        merge_form_payload(form_class, raw, fill_defaults=True),
        user=getattr(request, "user", None),
    )
    if form.is_valid():
        obj = form.save()
        crud_config.on_form_valid(request, form, obj, is_create=True)
        log_write(request.user, obj, ADDITION, "REST API")
        expand_fields = _resolve_expand_fields(request, crud_config)
        fields = crud_config._get_detail_fields() or crud_config.fields
        response = JsonResponse(
            _with_ignored(
                _shown(crud_config, request, _serialize(obj, fields, crud_config.api_extra_fields, expand_fields)),
                raw,
                form,
            ),
            status=201,
        )
        return _with_etag(response, obj)
    return JsonResponse({"errors": form.errors}, status=400)


def _if_match(request) -> list[str] | None:
    return row_versions.parse_if_match(request.headers.get("If-Match"))  # None only when absent


def _with_etag(response: HttpResponse, obj) -> HttpResponse:
    """Give a successful single-row answer the row's version as its ``ETag``,
    for the caller to send back in ``If-Match`` (row_versions.py)."""
    if 200 <= response.status_code < 300:
        version = row_versions.version_of(obj)
        if version:
            response["ETag"] = row_versions.etag(version)
    return response


def _precondition_failed(exc: row_versions.VersionMismatch) -> JsonResponse:
    response = _error(str(exc), 412, code="conflict")
    if exc.current:
        response["ETag"] = row_versions.etag(exc.current)
    return response


def _api_update(request, obj, crud_config):
    """Handle PUT/PATCH on detail endpoint.

    With ``If-Match``, the row is locked and compared first, and the write is
    made in the same transaction: a row changed since the caller read it is
    left alone (412) rather than overwritten."""
    expected = _if_match(request)
    if expected is None:
        return _with_etag(_api_write(request, obj, crud_config), obj)
    from django.db import transaction

    with transaction.atomic():
        try:
            row_versions.check(obj, expected)
        except row_versions.VersionMismatch as exc:
            return _precondition_failed(exc)
        return _with_etag(_api_write(request, obj, crud_config), obj)


def _api_write(request, obj, crud_config):
    from .form_bridge import build_form, merge_form_payload

    raw, err = _load_json_body(request)
    if err:
        return err

    form_class = crud_config.form_class or crud_config._make_form_class()

    if request.method == "PATCH":
        # Partial update: unspecified fields keep their current values (native
        # Python values — a populated JSONField round-trips instead of failing
        # "Enter a valid JSON." on its str() repr).
        data = merge_form_payload(
            form_class,
            raw,
            instance=obj,
            instance_fields=crud_config.fields or crud_config._get_detail_fields(),
        )
    else:
        data = merge_form_payload(form_class, raw)

    # user= for the same reason as create: re-pointing a scoped FK at another
    # tenant's row must fail validation here, not just on the HTML surface.
    form = build_form(form_class, data, instance=obj, user=getattr(request, "user", None))
    if form.is_valid():
        from .exceptions import Conflict

        try:
            obj = form.save()
        except Conflict as exc:  # changed between the form's check and the write (X1-1)
            return JsonResponse({"errors": {exc.field: [str(exc)]}}, status=409)
        crud_config.on_form_valid(request, form, obj, is_create=False)
        log_write(request.user, obj, CHANGE, "REST API")
        expand_fields = _resolve_expand_fields(request, crud_config)
        fields = crud_config._get_detail_fields() or crud_config.fields
        return JsonResponse(
            _with_ignored(
                _shown(crud_config, request, _serialize(obj, fields, crud_config.api_extra_fields, expand_fields)),
                raw,
                form,
            )
        )
    # A form that found the row changed since the caller read it says so (409).
    return JsonResponse({"errors": form.errors}, status=409 if getattr(form, "conflict", False) else 400)


def _api_export(qs, crud_config, fmt):
    """Handle ?format=csv|json on API list endpoint."""
    import tablib
    from django.utils import timezone

    fields = crud_config._get_list_fields()
    model = crud_config.model

    headers = []
    for f in fields:
        try:
            headers.append(str(model._meta.get_field(f).verbose_name).capitalize())
        except Exception:
            headers.append(f.replace("_", " ").capitalize())

    dataset = tablib.Dataset(headers=headers)
    for obj in qs.iterator():
        row = []
        for f in fields:
            val = getattr(obj, f, "")
            if hasattr(val, "isoformat"):
                val = val.isoformat()
            elif hasattr(val, "pk"):
                val = str(val)
            elif isinstance(val, bool):
                val = str(val).lower()
            row.append(val if val is not None else "")
        dataset.append(row)

    content_types = {"csv": "text/csv", "json": "application/json"}
    prefix = str(model._meta.verbose_name_plural).replace(" ", "_")
    datestamp = timezone.now().strftime("%Y-%m-%d")
    filename = f"{prefix}_{datestamp}.{fmt}"

    response = HttpResponse(
        getattr(dataset, fmt),
        content_type=content_types.get(fmt, "application/octet-stream"),
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


# ---------------------------------------------------------------------------
# Bulk API endpoints
# ---------------------------------------------------------------------------


def _make_api_bulk_delete_view(crud_config):
    """POST /api/{url_base}/bulk-delete/ — delete multiple objects."""
    from django.db import IntegrityError
    from django.db.models import ProtectedError, RestrictedError

    @api_route
    @csrf_exempt
    def api_bulk_delete(request):
        if request.method != "POST":
            return _error("Method not allowed", 405)

        user, err = _authenticate_api_request(request, checks_permissions=True)
        if err:
            return err
        perm_err = _check_api_permissions(request, crud_config, method="DELETE")
        if perm_err:
            return perm_err

        body, err = _load_json_body(request)
        if err:
            return err

        ids = body.get("ids", [])
        if not ids or not isinstance(ids, list):
            return _error("ids must be a non-empty list", 400)

        try:
            ids = crud_config._coerce_pks(ids)  # pk-type aware, not int-only
        except (ValueError, TypeError, DjangoValidationError):
            return _error(f"ids must be valid {crud_config.model._meta.pk.get_internal_type()} values", 400)

        qs = crud_config.get_detail_queryset(crud_config._get_queryset(), request).filter(pk__in=ids)
        objects = {obj.pk: obj for obj in qs}
        deleted_ids = []
        errors = {}

        for pk in ids:
            obj = objects.get(pk)
            if obj is None:
                errors[str(pk)] = "Not found"
                continue
            if not crud_config.can_delete(obj, request):
                errors[str(pk)] = "Permission denied"
                continue
            # A bulk action is a write to N single objects, so the per-object
            # hook applies here as much as on the detail route.
            try:
                crud_config.check_object_permission(obj, request)
                crud_config.check_cascade_permission(obj, request)
            except (PermissionDenied, Http404):
                errors[str(pk)] = "Permission denied"
                continue
            try:
                log_write(request.user, obj, DELETION, "REST API (bulk)")  # before delete
                from django.db import transaction

                with transaction.atomic():
                    crud_config.on_delete(request, obj)
                    obj.delete()
                deleted_ids.append(pk)
            except (ProtectedError, RestrictedError) as e:
                protected = getattr(e, "protected_objects", None) or getattr(e, "restricted_objects", set())
                name = type(next(iter(protected))).__name__ if protected else "other records"
                cnt = len(protected)
                s = "s" if cnt != 1 else ""
                errors[str(pk)] = f"Cannot delete — {cnt} {name} record{s} still linked."
            except IntegrityError:
                errors[str(pk)] = "Cannot delete — a database constraint prevented this action."
            except Exception:
                # The client gets a generic message; the traceback goes to the log.
                logger.exception("Bulk delete of %s pk=%s failed", crud_config.model.__name__, pk)
                errors[str(pk)] = "Delete failed — an unexpected error occurred."

        return JsonResponse(
            {
                "deleted": deleted_ids,
                "errors": errors,
                "message": f"Deleted {len(deleted_ids)} of {len(ids)}",
            }
        )

    return api_bulk_delete


def _make_api_bulk_update_view(crud_config):
    """POST /api/{url_base}/bulk-update/ — update multiple objects."""

    @api_route
    @csrf_exempt
    def api_bulk_update(request):
        if request.method != "POST":
            return _error("Method not allowed", 405)

        user, err = _authenticate_api_request(request, checks_permissions=True)
        if err:
            return err
        perm_err = _check_api_permissions(request, crud_config, method="PATCH")
        if perm_err:
            return perm_err

        body, err = _load_json_body(request)
        if err:
            return err

        ids = body.get("ids", [])
        fields_data = body.get("fields", {})
        if not ids or not isinstance(ids, list):
            return _error("ids must be a non-empty list", 400)
        if not fields_data or not isinstance(fields_data, dict):
            return _error("fields must be a non-empty dict", 400)

        try:
            ids = crud_config._coerce_pks(ids)  # pk-type aware, not int-only
        except (ValueError, TypeError, DjangoValidationError):
            return _error(f"ids must be valid {crud_config.model._meta.pk.get_internal_type()} values", 400)

        # Validate field names
        allowed = set(crud_config.can_bulk_update_fields())
        invalid = set(fields_data.keys()) - allowed
        if invalid:
            return _error(f"Fields not allowed for bulk update: {', '.join(sorted(invalid))}", 400)

        qs = crud_config.get_detail_queryset(crud_config._get_queryset(), request).filter(pk__in=ids)
        objects = {obj.pk: obj for obj in qs}
        updated = []
        errors = {}
        expand_fields = _resolve_expand_fields(request, crud_config)

        for pk in ids:
            obj = objects.get(pk)
            if obj is None:
                errors[str(pk)] = "Not found"
                continue
            if not crud_config.can_update(obj, request):
                errors[str(pk)] = "Permission denied"
                continue
            try:
                crud_config.check_object_permission(obj, request)  # see bulk-delete
            except (PermissionDenied, Http404):
                errors[str(pk)] = "Permission denied"
                continue

            # Build PATCH-style form
            from django.forms.models import model_to_dict

            from .form_bridge import build_form

            existing = model_to_dict(obj, fields=crud_config.fields or [])
            merged = QueryDict(mutable=True)
            for key, value in existing.items():
                if value is None:
                    merged[key] = ""
                elif isinstance(value, list):
                    merged.setlist(key, [str(v) for v in value])
                else:
                    merged[key] = str(value)
            for key, value in fields_data.items():
                merged[key] = str(value) if value is not None else ""

            form_class = crud_config.form_class or crud_config._make_form_class()
            form = build_form(
                form_class, merged, instance=obj, user=getattr(request, "user", None)
            )
            if form.is_valid():
                from .exceptions import Conflict

                try:
                    obj = form.save()
                except Conflict as exc:
                    errors[str(pk)] = {exc.field: [str(exc)]}
                    continue
                crud_config.on_form_valid(request, form, obj, is_create=False)
                log_write(request.user, obj, CHANGE, "REST API (bulk)")
                fields = crud_config._get_detail_fields() or crud_config.fields
                updated.append(
                    _shown(crud_config, request, _serialize(obj, fields, crud_config.api_extra_fields, expand_fields))
                )
            else:
                errors[str(pk)] = {k: [str(e) for e in v] for k, v in form.errors.items()}

        return JsonResponse(
            {
                "updated": updated,
                "errors": errors,
                "message": f"Updated {len(updated)} of {len(ids)}",
            }
        )

    return api_bulk_update


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------


def _resolve_token_expiry(requested_hours=None) -> int:
    """Return clamped token expiry in hours from settings."""
    default = getattr(settings, "SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS", 24)
    max_h = getattr(settings, "SMALLSTACK_LOGIN_TOKEN_MAX_HOURS", 168)
    if requested_hours is not None:
        try:
            requested_hours = int(requested_hours)
        except (ValueError, TypeError):
            requested_hours = default
    else:
        requested_hours = default
    return min(max(1, requested_hours), max_h)


def _user_json(user, extended=False):
    """Serialize a user to a dict for API responses."""
    data = {
        "id": user.pk,
        "username": user.get_username(),
        "email": getattr(user, "email", ""),
        "is_staff": user.is_staff,
    }
    if extended:
        data["first_name"] = getattr(user, "first_name", "")
        data["last_name"] = getattr(user, "last_name", "")
        data["is_active"] = user.is_active
        date_joined = getattr(user, "date_joined", None)
        data["date_joined"] = date_joined.isoformat() if date_joined else None
    return data


@api_route
@csrf_exempt
def api_auth_token(request: HttpRequest) -> JsonResponse:
    """Exchange username + password for a Bearer token (upsert).

    POST /api/auth/token/
    {"username": "alice", "password": "secret123", "expires_hours": 24, "client": "ios"}

    Upserts one login token per user *and client*: the active login token for
    that ``client`` (none named: the user's default one) gets a new key and
    expiry, and its old raw key stops working at once. A second client that
    names itself keeps its own token, so its login doesn't sign the first out
    (evaluation 56, T5-9). At most ``SMALLSTACK_LOGIN_TOKENS_PER_USER`` named
    clients are kept; a new one past that revokes the least recently used.
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    data, err = _load_json_body(request)
    if err:
        return err

    username = data.get("username", "").strip()
    password = data.get("password", "")
    if not username or not password:
        return _error("username and password are required", 400)
    client, client_err = _login_client(data.get("client"))
    if client_err:
        return _error(client_err, 400)

    from datetime import timedelta

    from django.contrib.auth import authenticate
    from django.utils import timezone

    from .models import APIToken

    # Pre-check: if axes is enabled and user is already locked out, return 403
    if getattr(settings, "AXES_ENABLED", True):
        from axes.handlers.proxy import AxesProxyHandler
        from axes.helpers import get_credentials

        credentials = get_credentials(username=username)
        if not AxesProxyHandler.is_allowed(request, credentials):
            return _lockout_response(request)

    user = authenticate(request, username=username, password=password)

    # Post-check: if this attempt just triggered lockout, return 403 JSON
    # (clear the flag so AxesMiddleware doesn't replace with HTML)
    if getattr(request, "axes_locked_out", False):
        setattr(request, "axes_locked_out", False)
        return _lockout_response(request)

    if user is None or not user.is_active:
        return _error("Invalid credentials", 401)

    # Compute expiry
    expiry_hours = _resolve_token_expiry(data.get("expires_hours"))
    expires_at = timezone.now() + timedelta(hours=expiry_hours)

    # Upsert: the active login token for this user and client.
    name = _login_token_name(client)
    existing = APIToken.objects.filter(user=user, token_type="login", is_active=True, name=name).first()

    raw_key, prefix, hashed = APIToken._generate_raw_key()

    if existing:
        existing.prefix = prefix
        existing.hashed_key = hashed
        existing.expires_at = expires_at
        existing.last_used_at = timezone.now()
        existing.save(update_fields=["prefix", "hashed_key", "expires_at", "last_used_at"])
    else:
        APIToken.objects.create(
            user=user,
            name=name,
            prefix=prefix,
            hashed_key=hashed,
            token_type="login",
            access_level="",
            expires_at=expires_at,
            last_used_at=timezone.now(),
        )
        if client:
            _cap_client_login_tokens(user)

    body = {
        "token": raw_key,
        "user": _user_json(user),
        "expires_at": expires_at.isoformat(),
    }
    if client:
        body["client"] = client
    return JsonResponse(body)


#: The default login token's name, and the prefix of a named client's.
LOGIN_TOKEN_NAME = "Login token"
LOGIN_CLIENT_MAX_LENGTH = 60


def _login_client(value: Any) -> tuple[str, str]:
    """``(client, "")`` for the optional ``client`` of a login, or ``("", why)``."""
    if value is None:
        return "", ""
    if not isinstance(value, str):
        return "", "client must be a string"
    from .logging import has_control_or_format_chars

    if has_control_or_format_chars(value):
        return "", "client must not contain control characters"
    client = " ".join(value.split())
    if len(client) > LOGIN_CLIENT_MAX_LENGTH:
        return "", f"client must be at most {LOGIN_CLIENT_MAX_LENGTH} characters"
    return client, ""


def _login_token_name(client: str) -> str:
    return f"{LOGIN_TOKEN_NAME} ({client})" if client else LOGIN_TOKEN_NAME


def _cap_client_login_tokens(user: Any) -> None:
    """Revoke a user's least recently used named-client login tokens past
    ``SMALLSTACK_LOGIN_TOKENS_PER_USER`` (default 10), so a script inventing a
    client per call can't pile up live tokens. The default one isn't counted."""
    from .models import APIToken

    cap = max(1, int(getattr(settings, "SMALLSTACK_LOGIN_TOKENS_PER_USER", 10)))
    named = (
        APIToken.objects.filter(user=user, token_type="login", is_active=True)
        .exclude(name=LOGIN_TOKEN_NAME)
        .order_by("-last_used_at", "-pk")
    )
    for token in named[cap:]:
        token.revoke()


@api_route
@csrf_exempt
def api_auth_register(request: HttpRequest) -> JsonResponse:
    """Create a new user and return a login token.

    POST /api/auth/register/
    {"username": "alice", "password": "secret123", "email": "alice@example.com"}

    Requires auth-level Bearer token.
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    user, err = _authenticate_api_request(request)
    if err:
        return err
    perm_err = _require_auth_token(request, "add")
    if perm_err:
        return perm_err

    if not getattr(settings, "SMALLSTACK_API_REGISTER_ENABLED", False):
        return _error("Registration is disabled", 403)

    data, err = _load_json_body(request)
    if err:
        return err

    username = data.get("username", "").strip()
    password = data.get("password", "")
    email = data.get("email", "").strip()

    if not username or not password:
        return _error("username and password are required", 400)

    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    User = get_user_model()

    # Check uniqueness
    if User.objects.filter(username=username).exists():
        return JsonResponse({"errors": {"username": ["A user with that username already exists."]}}, status=400)
    # The email too, whatever its case (accounts_user_email_ci_unique): a
    # taken one is a validation error, not an IntegrityError 500 (eval 48 G2-5).
    from apps.accounts.forms import EMAIL_TAKEN, email_taken

    if email and email_taken(email):
        return JsonResponse({"errors": {"email": [EMAIL_TAKEN]}}, status=400)

    # Validate password
    try:
        validate_password(password)
    except ValidationError as e:
        return JsonResponse({"errors": {"password": e.messages}}, status=400)

    # Create user — always non-staff, non-superuser. A concurrent request can
    # still take the username or email between the checks and the insert.
    from django.db import IntegrityError, transaction

    try:
        with transaction.atomic():
            new_user = User.objects.create_user(
                username=username,
                password=password,
                email=email,
                is_staff=False,
                is_superuser=False,
                is_active=True,
            )
    except IntegrityError:
        return JsonResponse(
            {"errors": {"__all__": ["A user with that username or email address already exists."]}}, status=400
        )

    from datetime import timedelta

    from django.utils import timezone

    from .models import APIToken

    expiry_hours = _resolve_token_expiry()
    expires_at = timezone.now() + timedelta(hours=expiry_hours)

    token, raw_key = APIToken.create_token(
        user=new_user,
        name="Login token",
        token_type="login",
        access_level="",
        expires_at=expires_at,
    )

    return JsonResponse(
        {
            "token": raw_key,
            "user": _user_json(new_user),
            "expires_at": expires_at.isoformat(),
        },
        status=201,
    )


@api_route
@csrf_exempt
def api_auth_me(request: HttpRequest) -> JsonResponse:
    """Return the authenticated user's profile.

    GET /api/auth/me/
    """
    if request.method != "GET":
        return _error("Method not allowed", 405)

    user, err = _authenticate_api_request(request)
    if err:
        return err

    return JsonResponse(_user_json(user))


@api_route
@csrf_exempt
def api_auth_password(request: HttpRequest) -> JsonResponse:
    """User changes their own password.

    POST /api/auth/password/
    {"current_password": "old123", "new_password": "new456"}
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    user, err = _authenticate_api_request(request)
    if err:
        return err

    data, err = _load_json_body(request)
    if err:
        return err

    current_password = data.get("current_password", "")
    new_password = data.get("new_password", "")

    if not current_password or not new_password:
        return _error("current_password and new_password are required", 400)

    if not user.check_password(current_password):
        return _error("Current password is incorrect", 400)

    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    try:
        validate_password(new_password, user=user)
    except ValidationError as e:
        return JsonResponse({"errors": {"new_password": e.messages}}, status=400)

    user.set_password(new_password)
    user.save(update_fields=["password"])

    return JsonResponse({"message": "Password updated"})


@api_route
@csrf_exempt
def api_auth_user_password(request: HttpRequest, user_id: int) -> JsonResponse:
    """System changes a user's password (no current password required).

    POST /api/auth/users/<id>/password/
    {"new_password": "new456"}

    Requires auth-level Bearer token.
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    caller, err = _authenticate_api_request(request)
    if err:
        return err
    perm_err = _require_auth_token(request)
    if perm_err:
        return perm_err

    data, err = _load_json_body(request)
    if err:
        return err

    new_password = data.get("new_password", "")
    if not new_password:
        return _error("new_password is required", 400)

    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    User = get_user_model()
    try:
        target_user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return _error("User not found", 404)
    perm_err = _require_auth_token(request, "change", target_user) or _require_sign_in_rule(request, target_user)
    if perm_err:
        return perm_err

    try:
        validate_password(new_password, user=target_user)
    except ValidationError as e:
        return JsonResponse({"errors": {"new_password": e.messages}}, status=400)

    target_user.set_password(new_password)
    target_user.save(update_fields=["password"])

    return JsonResponse({"message": "Password updated"})


def api_auth_password_requirements(request: HttpRequest) -> JsonResponse:
    """Return the active password validation rules.

    GET /api/auth/password-requirements/
    """
    if request.method != "GET":
        return _error("Method not allowed", 405)

    from django.contrib.auth.password_validation import password_validators_help_texts

    return JsonResponse({"requirements": password_validators_help_texts()})


@api_route
@csrf_exempt
def api_auth_user_deactivate(request: HttpRequest, user_id: int) -> JsonResponse:
    """System deactivates a user account and revokes all their tokens.

    POST /api/auth/users/<id>/deactivate/

    Requires auth-level Bearer token.
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    caller, err = _authenticate_api_request(request)
    if err:
        return err
    perm_err = _require_auth_token(request)
    if perm_err:
        return perm_err

    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from .models import APIToken

    User = get_user_model()
    try:
        target_user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return _error("User not found", 404)
    perm_err = _require_auth_token(request, "change", target_user)
    if perm_err:
        return perm_err

    target_user.is_active = False
    target_user.save(update_fields=["is_active"])

    # Revoke all active tokens for this user
    APIToken.objects.filter(user=target_user, is_active=True).update(
        is_active=False,
        revoked_at=timezone.now(),
    )

    return JsonResponse({"message": "User deactivated"})


@api_route
@csrf_exempt
def api_auth_users(request: HttpRequest) -> JsonResponse:
    """List and search users.

    GET /api/auth/users/?q=&page=&page_size=

    Requires auth-level Bearer token.
    """
    if request.method != "GET":
        return _error("Method not allowed", 405)

    user, err = _authenticate_api_request(request)
    if err:
        return err
    perm_err = _require_auth_token(request, "view")
    if perm_err:
        return perm_err

    from django.contrib.auth import get_user_model
    from django.db.models import Q

    User = get_user_model()
    qs = User.objects.all().order_by("pk")

    misspelt = _misspelt_params(request, ())
    if misspelt:
        return misspelt
    # Search (?q=, or ?search=)
    q = _search_term(request)
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(email__icontains=q))

    # Ordering
    ordering = request.GET.get("ordering", "").strip()
    if ordering:
        qs = _apply_ordering(qs, ordering, {"username", "email", "pk"})

    # Paginate
    items, page_meta = _paginate(request, qs)
    results = [_user_json(u, extended=True) for u in items]

    return JsonResponse({**page_meta, "results": results})


@api_route
@csrf_exempt
def api_auth_user_detail(request: HttpRequest, user_id: int) -> JsonResponse:
    """User detail and update.

    GET   /api/auth/users/<id>/   — detail
    PATCH /api/auth/users/<id>/   — update

    Requires auth-level Bearer token.
    """
    if request.method not in ("GET", "PATCH"):
        return _error("Method not allowed", 405)

    caller, err = _authenticate_api_request(request)
    if err:
        return err
    perm_err = _require_auth_token(request)
    if perm_err:
        return perm_err

    from django.contrib.auth import get_user_model

    User = get_user_model()
    try:
        target = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return _error("User not found", 404)

    if request.method == "GET":
        perm_err = _require_auth_token(request, "view")
        if perm_err:
            return perm_err
        return JsonResponse(_user_json(target, extended=True))

    # PATCH
    data, err = _load_json_body(request)
    if err:
        return err

    allowed_fields = {"email", "first_name", "last_name", "is_staff", "is_active"}
    unknown = set(data.keys()) - allowed_fields
    if unknown:
        errors = {f: [f"Field '{f}' is not allowed"] for f in unknown}
        return JsonResponse({"errors": errors}, status=400)

    # Changing an account (its staff and active flags included) needs
    # change_user, and only a superuser changes a superuser's account.
    perm_err = _require_auth_token(request, "change", target)
    if perm_err:
        return perm_err
    # A new email takes the password-reset link: the subset rule.
    if "email" in data and (data["email"] or "") != (target.email or ""):
        perm_err = _require_sign_in_rule(request, target)
        if perm_err:
            return perm_err

    update_fields = []
    for field, value in data.items():
        setattr(target, field, value)
        update_fields.append(field)

    if update_fields:
        from django.db import IntegrityError

        try:
            target.save(update_fields=update_fields)
        except IntegrityError:
            return JsonResponse({"errors": {"email": ["A user with that email already exists."]}}, status=400)

    return JsonResponse(_user_json(target, extended=True))


@api_route
@csrf_exempt
def api_auth_token_refresh(request: HttpRequest) -> JsonResponse:
    """Refresh a login token — regenerates key, extends expiry.

    POST /api/auth/token/refresh/
    Authorization: Bearer <login-token>
    Optional body: {"expires_hours": 48}

    Old key immediately stops working. Manual tokens are rejected.
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    user, err = _authenticate_api_request(request)
    if err:
        return err

    token = getattr(request, "_api_token", None)
    if not token or token.token_type != "login":
        return _error("Only login tokens can be refreshed", 403)

    from datetime import timedelta

    from django.utils import timezone

    from .models import APIToken

    # Parse optional expires_hours
    expires_hours = None
    if request.body:
        # Body is optional here — ignore a malformed/non-object body rather than 400.
        data, _ = _load_json_body(request)
        if data:
            expires_hours = data.get("expires_hours")

    expiry_hours = _resolve_token_expiry(expires_hours)
    expires_at = timezone.now() + timedelta(hours=expiry_hours)

    # Regenerate key
    raw_key, prefix, hashed = APIToken._generate_raw_key()
    token.prefix = prefix
    token.hashed_key = hashed
    token.expires_at = expires_at
    token.last_used_at = timezone.now()
    token.save(update_fields=["prefix", "hashed_key", "expires_at", "last_used_at"])

    return JsonResponse(
        {
            "token": raw_key,
            "user": _user_json(user),
            "expires_at": expires_at.isoformat(),
        }
    )


@api_route
@csrf_exempt
def api_auth_logout(request: HttpRequest) -> JsonResponse:
    """Revoke the caller's login token.

    POST /api/auth/logout/
    """
    if request.method != "POST":
        return _error("Method not allowed", 405)

    user, err = _authenticate_api_request(request)
    if err:
        return err

    token = getattr(request, "_api_token", None)
    if token:
        token.revoke()

    return JsonResponse({"message": "Logged out"})


@api_route
@csrf_exempt
def api_openapi_schema(request: HttpRequest) -> JsonResponse:
    """Return an OpenAPI 3.0.3 spec for all registered API endpoints.

    GET /api/schema/openapi.json
    No authentication required.
    """
    if request.method != "GET":
        return _error("Method not allowed", 405)

    return JsonResponse(build_served_spec(server_url=request.build_absolute_uri("/")))


def build_served_spec(server_url: str | None = None) -> dict[str, Any]:
    """The OpenAPI spec exactly as ``/api/schema/openapi.json`` serves it.

    CRUDView routes *and* ``register_api_path`` custom endpoints. api_doctor and
    the validity tests call this rather than ``build_openapi_spec`` directly —
    they used to omit ``custom_paths`` and so validated a spec nobody served.
    """
    from django.urls import get_resolver

    from .openapi import build_openapi_spec

    # Custom endpoints register when their urls/api modules import; loading
    # the URLconf makes a management command or test see what a request sees.
    get_resolver().url_patterns
    return build_openapi_spec(_api_registry, server_url=server_url, custom_paths=_custom_api_registry)


def _api_docs_response(request, template):
    """Render an API docs page with a relaxed CSP for CDN scripts."""
    from django.template.loader import render_to_string

    schema_url = request.build_absolute_uri("/api/schema/openapi.json")
    html = render_to_string(template, {"schema_url": schema_url}, request=request)
    response = HttpResponse(html, content_type="text/html")
    response["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: https:; "
        "connect-src 'self'; "
        "worker-src blob:; "
    )
    return response


def api_docs_swagger(request: HttpRequest) -> HttpResponse:
    """Serve Swagger UI pointing at the OpenAPI schema."""
    from django.middleware.csrf import get_token

    get_token(request)  # sets the csrftoken cookie "Try it out" sends on a session (G3-3)
    return _api_docs_response(request, "smallstack/api/swagger.html")


def api_docs_redoc(request: HttpRequest) -> HttpResponse:
    """Serve ReDoc pointing at the OpenAPI schema."""
    return _api_docs_response(request, "smallstack/api/redoc.html")


# ---------------------------------------------------------------------------
# Public re-exports — stable surface for downstream apps (apps.mcp, custom
# views, tests). We keep the leading-underscore implementations intact to
# preserve git blame and minimize the public-API surface to just the names
# below.
# ---------------------------------------------------------------------------

from .crud import _apply_list_filters as _apply_list_filters_impl  # noqa: E402
from .crud import _apply_list_search as _apply_list_search_impl  # noqa: E402

# Object → dict, honoring expand_fields + api_extra_fields.
serialize = _serialize
# Apply ?q= text search against crud_config.search_fields.
apply_search = _apply_list_search_impl
# Apply per-field query filters against crud_config.filter_fields.
apply_filters = _apply_list_filters_impl
# Apply ?ordering= against the validated set of allowed fields.
apply_ordering = _apply_ordering_fields
# Map a Django form field to an OpenAPI-shaped {type, required, ...} dict.
field_to_schema = _field_to_schema
# Build an endpoint-shape spec from a CRUDView (URL, fields, filters, etc.).
build_endpoint_schema = _build_endpoint_schema
