"""View as: a superuser browses the site as another account sees it, read-only.

The view lives in the admin's session (``SESSION_KEY``); nothing about the
other account changes. Two middlewares carry it:

* :class:`ViewAsMiddleware`, right after ``AuthenticationMiddleware``, swaps
  ``request.user`` for the viewed account and keeps the admin on
  ``request.real_user``. It re-checks the view on every request: the admin is
  still an active superuser, the account is still active and not a superuser,
  and the time box hasn't run out. A view that fails any of these ends.
* :class:`ViewAsReadOnlyMiddleware`, after ``ActivityMiddleware``, refuses
  every request that could change something (any method but GET, HEAD,
  OPTIONS) and runs the rest inside a transaction that always rolls back, so
  a page that writes as it renders (a notification marked read on arrival, a
  default created on first visit) leaves the database as it found it.

Who did it stays honest: access changes name the admin
(:func:`apps.access.context.current_actor`), the request log records the
admin, and starting and ending a view are access events
(``view_as_started`` / ``view_as_ended``) on the viewed account's history.

API tokens and MCP are untouched: a token always acts as its owner.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from apps.smallstack.redaction import redact_path

logger = logging.getLogger(__name__)

SESSION_KEY = "_smallstack_view_as"
#: How long one view lasts before it ends by itself.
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


def refusal(actor: Any, target: Any) -> str:
    """Why *actor* may not view the site as *target*, or "" when they may."""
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

    now = timezone.now()
    until = now + timedelta(minutes=MINUTES)
    request.session[SESSION_KEY] = {
        "user": target.pk,
        "username": target.get_username(),
        "started": now.isoformat(),
        "until": until.isoformat(),
        "back": back,
    }
    record(
        AccessEvent.Kind.VIEW_AS_STARTED,
        subject=target,
        actor=request.user,
        source=f"web:{redact_path(request.path)}",
        detail={"minutes": MINUTES, "until": until.isoformat()},
    )


def end(request: HttpRequest, reason: str) -> str:
    """End the session's view, record why, and put the admin back on
    ``request.user``. Returns where the view started from ("" if unknown)."""
    from .models import AccessEvent
    from .record import record

    state = request.session.pop(SESSION_KEY, None)
    view: ViewAs | None = getattr(request, "view_as", None)
    real = view.real_user if view is not None else getattr(request, "real_user", None) or request.user
    if view is not None:
        request.user = real
        request.view_as = None  # type: ignore[attr-defined]
    if not state:
        return ""
    target = get_user_model().objects.filter(pk=state.get("user")).first()
    started = _when(state.get("started"))
    detail: dict[str, Any] = {"reason": reason}
    if started is not None:
        detail["seconds"] = max(0, int((timezone.now() - started).total_seconds()))
    record(
        AccessEvent.Kind.VIEW_AS_ENDED,
        subject=target,
        subject_label=str(state.get("username", "")),
        actor=real if getattr(real, "is_authenticated", False) else None,
        source=f"web:{redact_path(request.path)}",
        detail=detail,
    )
    return str(state.get("back") or "")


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
        if state:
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
        if request.path_info in {_path("logout"), _path("public_logout")}:
            # Signing out ends the view first, so the sign-out is the admin's.
            end(request, "signed out")
            return self.get_response(request)
        if request.method not in SAFE_METHODS:
            return _refuse(request, view)
        with ExitStack() as stack:
            for alias in settings.DATABASES:
                stack.enter_context(transaction.atomic(using=alias))
            response = self.get_response(request)
            for alias in settings.DATABASES:
                transaction.set_rollback(True, using=alias)
        return response


def _refuse(request: HttpRequest, view: ViewAs) -> HttpResponse:
    """A change attempted while viewing: say why, and change nothing."""
    text = f"You're viewing as {view.user.get_username()}, read-only. Exit the view to make changes."
    if request.path_info.startswith("/api/") or "application/json" in request.headers.get("Accept", ""):
        return JsonResponse({"detail": text}, status=403)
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
