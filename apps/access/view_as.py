"""View as: a superuser browses the site as another account sees it, read-only.

The view lives in the admin's session (``SESSION_KEY``); nothing about the
other account changes. Two middlewares carry it:

* :class:`ViewAsMiddleware`, after ``AuthenticationMiddleware`` and after
  any other middleware that sets ``request.user`` (``TrustedProxyMiddleware``),
  swaps ``request.user`` for the viewed account and keeps the admin on
  ``request.real_user``. It re-checks the view on every request: View as is
  still on, the admin is still an active superuser, the account is still
  active and not a superuser, and the time box hasn't run out. A view that
  fails any of these ends.
* :class:`ViewAsReadOnlyMiddleware`, after ``ActivityMiddleware``, refuses
  every request that could change something (any method but GET, HEAD,
  OPTIONS) and runs the rest inside a transaction that always rolls back, so
  a page that writes as it renders (a notification marked read on arrival, a
  default created on first visit) leaves the database as it found it. It
  also adds the "you're viewing as" bar to every HTML page that lacks it.

``manage.py check`` warns when the two are out of that order
(``access.W101`` / ``access.W102``).

Who did it stays honest: access changes name the admin
(:func:`apps.access.context.current_actor`), the request log records the
admin (and the viewed account, on ``RequestLog.viewed_as``), and starting and
ending a view are access events (``view_as_started`` / ``view_as_ended``) on
the viewed account's history. A view's end is recorded when the next request
notices it, at the time it actually ended (an expired view ends at its
expiry); one whose session died first is closed when the admin next signs in
or starts another view.

A request authenticated by an API token (``Authorization: Bearer`` or ``Basic``) is never
in the view, even when the browser also sends the admin's session: the token
acts as its owner, with its owner's rights.

Settings: ``SMALLSTACK_VIEW_AS_ENABLED`` (default on) and
``SMALLSTACK_VIEW_AS_MAX_MINUTES`` (default 30).
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db import transaction
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from apps.smallstack.redaction import redact_path

logger = logging.getLogger(__name__)

SESSION_KEY = "_smallstack_view_as"
#: How long one view lasts before it ends by itself, unless
#: ``SMALLSTACK_VIEW_AS_MAX_MINUTES`` says otherwise.
MINUTES = 30
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class ViewAs:
    """The view in progress, on ``request.view_as``."""

    user: Any
    real_user: Any
    started: datetime
    until: datetime
    back: str


def enabled() -> bool:
    """Whether View as is on (``SMALLSTACK_VIEW_AS_ENABLED``, default on)."""
    return bool(getattr(settings, "SMALLSTACK_VIEW_AS_ENABLED", True))


def max_minutes() -> int:
    """How long one view lasts (``SMALLSTACK_VIEW_AS_MAX_MINUTES``, default 30)."""
    try:
        return max(1, int(getattr(settings, "SMALLSTACK_VIEW_AS_MAX_MINUTES", MINUTES)))
    except (TypeError, ValueError):
        return MINUTES


#: Both must be in ``MIDDLEWARE`` for a view to happen and stay read-only.
REQUIRED_MIDDLEWARE = (
    "apps.access.view_as.ViewAsMiddleware",
    "apps.access.view_as.ViewAsReadOnlyMiddleware",
)


def missing_middleware() -> list[str]:
    """The View as middleware this project's ``MIDDLEWARE`` leaves out (a list
    that predates View as, say). Without them a start would record a view that
    never happens, or one that isn't read-only (eval 48 G3-2)."""
    installed = set(getattr(settings, "MIDDLEWARE", []) or [])
    return [name for name in REQUIRED_MIDDLEWARE if name not in installed]


def refusal(actor: Any, target: Any) -> str:
    """Why *actor* may not view the site as *target*, or "" when they may."""
    if not enabled():
        return "View as is turned off on this site (SMALLSTACK_VIEW_AS_ENABLED)."
    missing = missing_middleware()
    if missing:
        return (
            "View as isn't installed on this site: MIDDLEWARE is missing "
            + ", ".join(name.rsplit(".", 1)[-1] for name in missing)
            + " (see manage.py check)."
        )
    if not (actor is not None and actor.is_authenticated and actor.is_active and actor.is_superuser):
        return "Viewing the site as another account needs an active superuser."
    if target.pk == actor.pk:
        return "That's your own account."
    if not target.is_active:
        return "A deactivated account can't sign in, so there's nothing to view as."
    if target.is_superuser:
        return "A superuser sees everything; view as an account with less access."
    return ""


def start(request: HttpRequest, target: Any, back: str = "") -> None:
    """Begin viewing as *target* in this session and record it."""
    from .models import AccessEvent
    from .record import record

    close_lapsed(request.user)
    now = timezone.now()
    minutes = max_minutes()
    until = now + timedelta(minutes=minutes)
    # Names this view on its start and end events, so its end is found again.
    view = secrets.token_hex(6)
    request.session[SESSION_KEY] = {
        "user": target.pk,
        "username": target.get_username(),
        "started": now.isoformat(),
        "until": until.isoformat(),
        "back": back,
        "view": view,
    }
    record(
        AccessEvent.Kind.VIEW_AS_STARTED,
        subject=target,
        actor=request.user,
        source=f"web:{redact_path(request.path)}",
        detail={"minutes": minutes, "until": until.isoformat(), "view": view},
    )


def end(request: HttpRequest, reason: str) -> str:
    """End the session's view, record why, and put the admin back on
    ``request.user``. Returns where the view started from ("" if unknown)."""
    state = request.session.pop(SESSION_KEY, None)
    view: ViewAs | None = getattr(request, "view_as", None)
    real = view.real_user if view is not None else getattr(request, "real_user", None) or request.user
    if view is not None:
        request.user = real
        request.view_as = None  # type: ignore[attr-defined]
    if not state:
        return ""
    target = get_user_model().objects.filter(pk=state.get("user")).first()
    _record_end(
        state,
        reason,
        subject=target,
        actor=real if getattr(real, "is_authenticated", False) else None,
        source=f"web:{redact_path(request.path)}",
    )
    return str(state.get("back") or "")


def _record_end(state: dict[str, Any], reason: str, *, subject: Any, actor: Any, source: str) -> None:
    """Record ``view_as_ended`` for the view *state* describes, once.

    An expired view ended at its expiry, whenever that is noticed: the event
    is dated then, and its ``seconds`` are capped at the time box."""
    from .models import AccessEvent
    from .record import record

    view_id = str(state.get("view") or "")
    if view_id and AccessEvent.objects.filter(kind=AccessEvent.Kind.VIEW_AS_ENDED, detail__view=view_id).exists():
        return  # already closed (by a sign-in sweep while this session slept)
    now = timezone.now()
    started = _when(state.get("started"))
    until = _when(state.get("until"))
    ended_at = min(now, until) if reason == "expired" and until is not None else now
    detail: dict[str, Any] = {"reason": reason}
    if view_id:
        detail["view"] = view_id
    if started is not None:
        detail["seconds"] = max(0, int((ended_at - started).total_seconds()))
    if reason == "expired" and until is not None:
        detail["until"] = until.isoformat()
    event = record(
        AccessEvent.Kind.VIEW_AS_ENDED,
        subject=subject,
        subject_label=str(state.get("username", "")),
        actor=actor,
        source=source,
        detail=detail,
    )
    if event is not None and ended_at < now:
        AccessEvent.objects.filter(pk=event.pk).update(at=ended_at)


def close_lapsed(actor: Any) -> int:
    """Record the end of *actor*'s views that expired without any request
    noticing (the session expired, was cleared, or the browser went away).
    Called when the admin signs in and when they start a view. Returns how
    many it closed."""
    from .models import AccessEvent

    if actor is None or not getattr(actor, "is_authenticated", False):
        return 0
    started = list(
        AccessEvent.objects.filter(kind=AccessEvent.Kind.VIEW_AS_STARTED, actor=actor, detail__has_key="view")
        .select_related("subject")
        .order_by("-at")[:50]
    )
    if not started:
        return 0
    closed = set(
        AccessEvent.objects.filter(kind=AccessEvent.Kind.VIEW_AS_ENDED, actor=actor, detail__has_key="view")
        .values_list("detail__view", flat=True)
    )
    now = timezone.now()
    count = 0
    for event in started:
        view_id = event.detail.get("view")
        until = _when(event.detail.get("until"))
        if view_id in closed or until is None or until > now:
            continue
        state = {
            "view": view_id,
            "username": event.subject_label,
            "started": event.at.isoformat(),
            "until": until.isoformat(),
        }
        _record_end(state, "expired", subject=event.subject, actor=actor, source="sign-in")
        count += 1
    return count


@receiver(user_logged_out, dispatch_uid="access_view_as_signed_out")
def _signed_out(sender: Any, request: HttpRequest | None = None, **kwargs: Any) -> None:
    """Any sign-out (the logout page, a custom or SSO sign-out calling
    ``django.contrib.auth.logout``) ends a view in progress."""
    session = getattr(request, "session", None)
    if request is not None and session is not None and session.get(SESSION_KEY):
        end(request, "signed out")


@receiver(user_logged_in, dispatch_uid="access_view_as_signed_in")
def _signed_in(sender: Any, request: HttpRequest | None = None, user: Any = None, **kwargs: Any) -> None:
    if getattr(user, "is_superuser", False):
        try:
            close_lapsed(user)
        except Exception:  # noqa: BLE001 — an audit sweep never blocks a sign-in
            logger.exception("view_as: could not close lapsed views for %s", user)


def _when(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def _check(real: Any, state: dict[str, Any]) -> tuple[Any, str]:
    """The viewed account, or ``(None, why the view ends)``."""
    until = _when(state.get("until"))
    if until is None or timezone.now() >= until:
        return None, "expired"
    pk = state.get("user")
    target = get_user_model().objects.filter(pk=pk).first() if pk is not None else None
    if target is None:
        return None, "account deleted"
    why = refusal(real, target)
    if why:
        return None, "no longer allowed"
    return target, ""


class ViewAsMiddleware:
    """Swaps ``request.user`` for the account being viewed. Sits right after
    ``AuthenticationMiddleware``, before ``ActorMiddleware``."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.view_as = None  # type: ignore[attr-defined]
        session = getattr(request, "session", None)
        state = session.get(SESSION_KEY) if session is not None else None
        if state and not token_request(request):
            real = request.user
            target, why = _check(real, state)
            if target is None:
                end(request, why)
            else:
                request.real_user = real  # type: ignore[attr-defined]
                request.user = target
                request.view_as = ViewAs(  # type: ignore[attr-defined]
                    user=target,
                    real_user=real,
                    started=_when(state.get("started")) or timezone.now(),
                    until=_when(state.get("until")) or timezone.now(),
                    back=str(state.get("back") or ""),
                )

                async def auser() -> Any:
                    return target

                request.auser = auser  # type: ignore[attr-defined]
        return self.get_response(request)


def token_request(request: HttpRequest) -> bool:
    """Whether the API answers *request* as an API token's owner: it goes to an
    API route (``authorization.api_route``: REST, the dashboards, datasets and
    calendar JSON routes, ``/mcp``), and its ``Authorization: Bearer`` or
    ``Basic`` header (the scheme in any case) holds a live token, read as REST
    reads it. The session's view then has no part in it.

    Anything else stays in the view (evaluation 56, G6-5, H1-3): a header that
    doesn't authenticate (``Bearer junk``, a revoked token), which REST answers
    401 either way; and **any** token on an HTML page, which never reads
    tokens and would otherwise answer as the admin's own session, out of
    read-only."""
    from apps.smallstack.authorization import carries_token, request_is_api_route

    if not carries_token(request) or not request_is_api_route(request):
        return False
    from apps.smallstack.api import authorization_authenticates

    return authorization_authenticates(request)


#: The sign-out routes: a POST to one is let through as the admin (the site's
#: own and Django admin's "Log out").
SIGN_OUT_ROUTES = ("logout", "admin:logout")


def _sign_out_paths() -> set[str]:
    return {path for path in map(_path, SIGN_OUT_ROUTES) if path}


def _path(name: str) -> str:
    try:
        return reverse(name)
    except NoReverseMatch:
        return ""


class ViewAsReadOnlyMiddleware:
    """Keeps a view read-only: refuses changing requests and rolls back the
    rest. Sits after ``ActivityMiddleware``, so the request log entry (which
    names the admin) is written outside the rolled-back transaction."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        view: ViewAs | None = getattr(request, "view_as", None)
        if view is None:
            return self.get_response(request)
        if request.path_info == _path("access:view_as_exit"):
            return self.get_response(request)
        if request.method == "POST" and request.path_info in _sign_out_paths():
            # Signing out is the admin's: the logout view sees them, and the
            # user_logged_out receiver (_signed_out) ends the view. A GET to a
            # logout URL is an ordinary read and ends nothing; a POST that
            # fails its CSRF check signs no one out and ends nothing either.
            request.user = view.real_user

            async def auser() -> Any:
                return view.real_user

            request.auser = auser  # type: ignore[attr-defined]
            return self.get_response(request)
        if request.method not in SAFE_METHODS:
            return _refuse(request, view)
        with ExitStack() as stack:
            for alias in settings.DATABASES:
                stack.enter_context(transaction.atomic(using=alias))
            response = self.get_response(request)
            for alias in settings.DATABASES:
                transaction.set_rollback(True, using=alias)
        return _with_bar(request, response)


_BAR_MARK = b'class="view-as-bar"'


def _with_bar(request: HttpRequest, response: HttpResponse) -> HttpResponse:
    """Add the viewing-as bar to an HTML page that doesn't carry it already:
    Django admin, Swagger, the blog and status pages, error pages, any page
    on a base template of its own."""
    if getattr(request, "view_as", None) is None or getattr(response, "streaming", False):
        return response
    if not response.get("Content-Type", "").startswith("text/html"):
        return response
    content = response.content
    at = content.lower().rfind(b"</body>")
    if at < 0 or _BAR_MARK in content:
        return response
    try:
        bar = render_to_string("access/includes/view_as_bar.html", request=request).encode(response.charset)
    except Exception:  # noqa: BLE001 — the bar never breaks the page it decorates
        logger.exception("view_as: could not render the bar")
        return response
    response.content = content[:at] + bar + content[at:]
    if response.has_header("Content-Length"):
        response["Content-Length"] = str(len(response.content))
    return response


def _answers_json(request: HttpRequest) -> bool:
    """Whether a refusal goes back as JSON: the request is for an API route
    (``authorization.api_route``, whatever its path), an ``/api/`` path, or
    the client asked for JSON."""
    if request.path_info.startswith("/api/") or "application/json" in request.headers.get("Accept", ""):
        return True
    from apps.smallstack.authorization import request_is_api_route

    return request_is_api_route(request)


def _refuse(request: HttpRequest, view: ViewAs) -> HttpResponse:
    """A change attempted while viewing: say why, and change nothing."""
    text = f"You're viewing as {view.user.get_username()}, read-only. Exit the view to make changes."
    if _answers_json(request):
        # The error envelope, built here as well: the envelope middleware
        # leaves /mcp alone, and an API client must see a refusal, not a 302
        # its fetch() follows to a 200 page (evaluation 56, H3-1).
        from apps.smallstack.error_envelope import envelope

        return JsonResponse(envelope({"detail": text}, 403), status=403)
    if request.headers.get("HX-Request"):
        # A bare 403: htmx swaps nothing. No refresh and no flash message, as
        # pages post in the background too (theme.js saves the theme on every
        # load), and a refresh would post again, round and round.
        return HttpResponse(text, status=403, content_type="text/plain; charset=utf-8")
    messages.warning(request, text)
    referer = request.headers.get("Referer", "")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return HttpResponseRedirect(referer)
    return HttpResponse(text, status=403, content_type="text/plain; charset=utf-8")
