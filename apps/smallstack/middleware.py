"""
SmallStack middleware.
"""

import logging
import re
import uuid
import zoneinfo
from collections.abc import Callable

from django.conf import settings
from django.http import FileResponse, HttpRequest, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.middleware.gzip import GZipMiddleware
from django.utils import timezone

from .logging import bind_request_id, reset_request_id

logger = logging.getLogger(__name__)


def health_response() -> JsonResponse:
    """Build the ``/health/`` response (database connectivity probe).

    Shared by the health view (``config.views.health_check``) and
    ``HealthCheckMiddleware`` so the two can never drift.
    """
    from django.db import connection

    db_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception as e:  # pragma: no cover - exercised via the view's tests
        db_ok = False
        logger.error("Health check: database unreachable — %s", e)

    payload = {"status": "ok" if db_ok else "error", "database": "ok" if db_ok else "unreachable"}
    return JsonResponse(payload, status=200 if db_ok else 503)


class HealthCheckMiddleware:
    """Answer ``/health/`` before ALLOWED_HOSTS validation runs.

    Proxy / load-balancer health checks (kamal-proxy, ALBs, k8s) hit the
    container by IP, so they send a ``Host`` header that can't be predicted
    and isn't in ``ALLOWED_HOSTS``. Handling ``/health/`` here — first in the
    chain, before SecurityMiddleware/CommonMiddleware call ``get_host()`` —
    lets the probe succeed WITHOUT ``ALLOWED_HOSTS=*`` (which would disable
    Host-header validation for the whole site). Must stay first in MIDDLEWARE.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path == "/health/":
            return health_response()
        return self.get_response(request)


#: What an incoming ``X-Request-ID`` may hold to be reused: the ids load
#: balancers and proxies send (UUIDs, hex, ``req_…``, ``Root=1-…``), at most 128
#: characters. Anything else, a terminal escape sequence or a newline included,
#: is replaced by a fresh id (evaluation 56, H1-2).
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:@/+=-]{1,128}")


def incoming_request_id(value: str | None) -> str:
    """``value`` when it is a safe request id (``REQUEST_ID_RE``), else a new one."""
    if value and REQUEST_ID_RE.fullmatch(value):
        return value
    return f"req_{uuid.uuid4()}"


class RequestIDMiddleware:
    """Attach a unique request ID to every request/response.

    If the incoming request already carries an ``X-Request-ID`` header
    (e.g. from a load balancer) made of safe characters (``REQUEST_ID_RE``),
    that value is reused.  Otherwise a new UUID is generated: the id goes into
    log lines, the request log and a response header, so a client can't put
    control characters there.

    The ID is stored on ``request.id`` for downstream code, returned in the
    ``X-Request-ID`` response header so clients can reference it, and bound
    into the logging context so every log line emitted while handling this
    request carries ``request_id`` — which is what makes "user reported an
    error, here's their request ID" a one-search answer.
    """

    HEADER = "X-Request-ID"

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request_id = incoming_request_id(request.META.get("HTTP_X_REQUEST_ID"))
        # Dynamic attribute read back by logging/templates — setattr keeps the
        # type checker happy without a custom HttpRequest subclass.
        setattr(request, "id", request_id)

        # Must be reset in `finally`: WSGI worker threads are reused, and a
        # leaked value would tag the *next* request on this thread with the
        # previous request's ID.
        token = bind_request_id(request_id)
        try:
            response = self.get_response(request)
        finally:
            reset_request_id(token)

        response[self.HEADER] = request_id
        # An API token's rate-limit budget, when its call was counted: on every
        # answer, not only the 429 (rate_limits.add_headers).
        from .rate_limits import add_headers

        add_headers(request, response)
        return response


class TimezoneMiddleware:
    """Activate the user's timezone for the duration of each request.

    When a logged-in user has a timezone set on their profile, Django's
    template filters (like |date) will automatically display datetimes in
    that timezone.  Falls back to the system TIME_ZONE setting.

    Caches resolved timezone info on the request object so template tags
    can access it without repeated database queries:
        request._tz_user    – ZoneInfo for display (user or server fallback)
        request._tz_server  – ZoneInfo for server TIME_ZONE
        request._tz_differs – True when user TZ ≠ server TZ
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        server_tz = zoneinfo.ZoneInfo(settings.TIME_ZONE)
        user_tz = server_tz

        try:
            if hasattr(request, "user") and request.user.is_authenticated:
                user_tz = request.user.profile.get_timezone()
        except Exception:
            # Broad by design: never let a missing profile / bad tz break a request.
            # Log at debug and fall back to the server timezone set above.
            logger.debug("TimezoneMiddleware: falling back to server tz", exc_info=True)

        # Cache on request for template tags (dynamic attributes — see above).
        setattr(request, "_tz_user", user_tz)
        setattr(request, "_tz_server", server_tz)
        setattr(request, "_tz_differs", str(user_tz) != str(server_tz))

        timezone.activate(user_tz)
        try:
            return self.get_response(request)
        finally:
            # Don't leave this viewer's zone active on the thread after the
            # request: code that runs next on it (a test, an in-thread task)
            # would read "now" in their zone.
            timezone.deactivate()


class HtmxLoginRedirectMiddleware:
    """Convert login redirects to full-page navigations for HTMX requests.

    When an HTMX fragment request hits a LoginRequired redirect, Django
    returns a 302 to the login page. HTMX follows it and injects the login
    page HTML into the target element. This middleware detects that case
    and responds with HX-Redirect so the browser does a proper navigation.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)

        if getattr(request, "htmx", False) and response.status_code in (301, 302) and hasattr(response, "url"):
            redirect_url = response.url
            resp = HttpResponse(status=200)
            resp["HX-Redirect"] = redirect_url
            return resp

        return response


#: Formats that are compressed already: gzipping them again costs CPU for nothing.
#: (``image/svg+xml`` is text, so it isn't here.)
_COMPRESSED_TYPES = (
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
    "video/",
    "audio/",
    "font/woff",
    "application/zip",
    "application/gzip",
    "application/x-gzip",
    "application/x-bzip2",
    "application/x-xz",
    "application/x-7z-compressed",
    "application/zstd",
)


class CompressionMiddleware(GZipMiddleware):
    """``GZipMiddleware`` that leaves file downloads and compressed formats alone.

    Gzipping a ``FileResponse`` (a backup download) dropped its Content-Length,
    so the browser couldn't show progress, and a PNG, ZIP or video only gets
    bigger. Everything else (HTML, JSON, CSV, SVG, streamed exports) is gzipped
    as before. Sits where GZipMiddleware did: below WhiteNoise, above anything
    that reads or rewrites a response body.
    """

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        if isinstance(response, FileResponse):
            return response
        content_type = response.get("Content-Type", "").lower()
        if content_type.startswith(_COMPRESSED_TYPES):
            return response
        return super().process_response(request, response)


class PermissionsPolicyMiddleware:
    """Send ``settings.SMALLSTACK_PERMISSIONS_POLICY`` as the Permissions-Policy
    header on every response that doesn't set its own. Blank sends none."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        policy = getattr(settings, "SMALLSTACK_PERMISSIONS_POLICY", "")
        if policy and not response.has_header("Permissions-Policy"):
            response["Permissions-Policy"] = policy
        return response
