"""Bundled datasets for telemetry: captured log records and capture windows."""

from __future__ import annotations

from typing import Optional
from urllib.parse import urlencode

from django.db.models import QuerySet
from django.http import HttpRequest
from django.urls import reverse

from apps.calendar import register_calendar
from apps.datasets.framework import framework_dataset

from .models import LogCaptureWindow, LogRecord
from .queries import visible_records


def _log_record_link(record: LogRecord) -> Optional[str]:
    """The logs page showing this record's request (or trace) — the detail
    route is an HTMX partial, not a page of its own."""
    if record.request_id:
        return reverse("telemetry:logs") + "?" + urlencode({"request_id": record.request_id})
    if record.trace_id:
        return reverse("telemetry:logs") + "?" + urlencode({"trace_id": record.trace_id})
    return None


def _logs_page(_window: LogCaptureWindow) -> str:
    return reverse("telemetry:logs")


@framework_dataset(
    "smallstack_log_records",
    label="Log records",
    description=(
        "Captured log lines: time, level, logger, message, source location and the request/trace ids they "
        "belong to. Exception tracebacks and extra payloads are left out."
    ),
    columns=[
        "ts",
        "level",
        "level_no",
        "logger",
        "message",
        "module",
        "func",
        "line",
        "request_id",
        "trace_id",
        "exc_type",
    ],
    # Free text (eval 49 T3-9): a "contains…" box and is-empty, never probed for choices.
    filterable=["ts", "level", "logger", "module", "request_id", "trace_id", "exc_type", "message"],
    free_text=["message"],
    link=_log_record_link,
    # A restricted logger's records (the access events) are left out for a
    # viewer who may not read them, as on the log viewer (queries.visible_records).
    per_user=True,
)
def log_records(request: HttpRequest | None = None) -> QuerySet[LogRecord]:
    return visible_records(LogRecord.objects.all(), getattr(request, "user", None))


@framework_dataset(
    "smallstack_log_capture_windows",
    label="Log capture windows",
    description="Time-boxed capture windows: the level captured, who opened it, when it started and when it expires.",
    columns=["level", "started_at", "expires_at", "started_by", "note"],
    # Free text (eval 49 T3-9): a "contains…" box and is-empty, never probed for choices.
    filterable=["level", "started_at", "expires_at", "started_by", "note"],
    free_text=["note"],
    link=_logs_page,
)
def log_capture_windows() -> QuerySet[LogCaptureWindow]:
    return LogCaptureWindow.objects.all()


# ---------------------------------------------------------------------------
# Calendar protocol
# ---------------------------------------------------------------------------

register_calendar(
    "smallstack_log_capture_windows",
    start="started_at",
    end="expires_at",
    title=lambda w: f"{w.level} capture",
    subtitle="note",
    label="Log capture windows",
    description="Time-boxed capture windows, spanning from when they opened to when they expire.",
)
