"""An incoming ``X-Request-ID`` is reused only when it is a safe id (evaluation 56, H1-2).

The header went raw into the text log's ``request_id=`` suffix, the response
header and ``RequestLog.request_id``: an unauthenticated request wrote real
terminal escape sequences (cursor up, erase line) into the console log, so the
previous line could be rewritten into a forged one. Driven through the real
request cycle (test Client → middleware → Django's own 404 log line).
"""

from __future__ import annotations

import logging

import pytest
from django.test import Client

from apps.activity.models import RequestLog
from apps.smallstack.logging import RequestContextFilter, TextFormatter
from apps.smallstack.middleware import REQUEST_ID_RE

pytestmark = pytest.mark.django_db

FORGED = "H1A\x1b[1A\x1b[2K2026-12-28 00:00:00,000 INFO apps.mcp.oauth_views OAUTH AUTHORIZE allowed client_id=FORGED"


def _get_404(request_id: str) -> tuple:
    lines: list[str] = []
    formatter = TextFormatter(fmt="{levelname} {name} {message}", style="{")

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(formatter.format(record))

    handler = _Collect()
    handler.addFilter(RequestContextFilter())
    log = logging.getLogger("django.request")
    disabled, level = log.disabled, log.level
    log.disabled = False
    log.setLevel(logging.WARNING)
    log.addHandler(handler)
    try:
        response = Client(headers={"x-request-id": request_id}).get("/h1-nope-reqid/")
    finally:
        log.removeHandler(handler)
        log.disabled, log.level = disabled, level
    return response, lines


@pytest.mark.parametrize(
    "header",
    [FORGED, "H1B\rH1CRFORGED", "H1C H1U2028", "H1E\x0bH1VT", "has space", "x" * 129, "<script>"],
)
def test_an_unsafe_request_id_is_replaced_everywhere_it_goes(header):
    response, lines = _get_404(header)
    assert response.status_code == 404
    echoed = response["X-Request-ID"]
    assert echoed != header and echoed.startswith("req_")
    # The log line: one line, carrying the fresh id, nothing from the header.
    line = next(x for x in lines if "Not Found" in x)
    assert "\x1b" not in line and "\r" not in line and "\n" not in line
    assert "FORGED" not in line and line.endswith(f"request_id={echoed}")
    # The request log row (read back) has the fresh id too.
    assert RequestLog.objects.filter(path="/h1-nope-reqid/").latest("pk").request_id == echoed


@pytest.mark.parametrize(
    "header",
    [
        "req_5f0c6c1e-8f0a-4bde-9a51-0b8f4f1e8d11",
        "0af7651916cd43dd8448eb211c80319c",
        "Root=1-67891233-abcdef012345678912345678",
        "x" * 128,
    ],
)
def test_a_load_balancers_request_id_is_still_reused(header):
    assert REQUEST_ID_RE.fullmatch(header)
    response, lines = _get_404(header)
    assert response["X-Request-ID"] == header
    assert next(x for x in lines if "Not Found" in x).endswith(f"request_id={header}")
    assert RequestLog.objects.filter(path="/h1-nope-reqid/").latest("pk").request_id == header


def test_the_text_suffix_is_escaped_whatever_set_it():
    """A call site's ``extra={"request_id": …}`` doesn't pass the middleware's check."""
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", None, None)
    record.request_id = "a\nINFO forged"
    record.trace_id = "t\x1b[2K"
    line = TextFormatter(fmt="{message}", style="{").format(record)
    assert line == "hello request_id=a\\nINFO forged trace_id=t\\x1b[2K"
