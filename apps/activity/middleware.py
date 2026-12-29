"""Middleware for tracking HTTP request activity."""

import logging
import time
from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse

from apps.smallstack.logging import escape_control_chars
from apps.smallstack.redaction import redact_path

logger = logging.getLogger(__name__)


class ActivityMiddleware:
    """Records HTTP requests to the RequestLog table.

    Skips excluded paths and captures timing. Pruning is handled
    separately by the `prune_activity` management command on a schedule.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        self.exclude_paths = getattr(
            settings,
            "ACTIVITY_EXCLUDE_PATHS",
            ["/static/", "/media/", "/favicon.ico", "/health/", "/admin/jsi18n/", "/__debug__/"],
        )

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if self._should_skip(request.path):
            return self.get_response(request)

        from .reads import close_marker, open_marker

        start = time.monotonic()
        token = open_marker()
        try:
            response = self.get_response(request)
        finally:
            reads_log = close_marker(token)
        elapsed_ms = int((time.monotonic() - start) * 1000)

        try:
            self._record(request, response, elapsed_ms, reads_log=reads_log)
        except Exception:
            logger.exception("Failed to record activity log")

        return response

    def _should_skip(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.exclude_paths)

    def _record(
        self, request: HttpRequest, response: HttpResponse, elapsed_ms: int, *, reads_log: bool = False
    ) -> None:
        from .models import RequestLog

        # A superuser viewing the site as someone (apps.access.view_as) made
        # the request: their activity, not the viewed account's.
        user = getattr(request, "real_user", None) or getattr(request, "user", None)
        if user and not user.is_authenticated:
            user = None
        view = getattr(request, "view_as", None)

        route = self._route(request)
        RequestLog.objects.create(
            # A reset, invite or newsletter link carries its one-time token in
            # the path; the Activity pages show paths to every staff account,
            # so the token is replaced here, before it is stored (G3-1).
            # A NUL (or other control character) is written as its escape:
            # Postgres can't store one, and a request that dropped out of the
            # log on that is one a scanner could hide (evaluation 56, P1-14).
            path=escape_control_chars(redact_path(request.path, route))[:2048],
            route=route,
            method=request.method or "",
            status_code=response.status_code,
            user=user,
            viewed_as=view.user if view is not None else None,
            api_token=getattr(request, "_api_token", None),
            request_id=getattr(request, "id", ""),
            response_time_ms=elapsed_ms,
            ip_address=self._get_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", "").replace("\x00", "\\x00")[:4096],
            reads_log=reads_log,
        )

    @staticmethod
    def _route(request: HttpRequest) -> str:
        """The matched URL pattern, "/"-prefixed, or "" when the URLconf had no match."""
        match = getattr(request, "resolver_match", None)
        if match is None:
            return ""
        return ("/" + (match.route or ""))[:255]

    def _get_ip(self, request: HttpRequest) -> str | None:
        from apps.smallstack.client_ip import get_client_ip

        return get_client_ip(request)
