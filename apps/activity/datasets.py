"""Bundled dataset for activity: the request log."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.datasets.framework import framework_dataset

from .models import RequestLog


@framework_dataset(
    "smallstack_requests",
    label="Requests",
    description=(
        "One row per logged HTTP request: path, matched route, method, status, latency, who made it and from where. "
        "A request that read this dataset (a poll of a metric over it) isn't a row of it, so reading a count "
        "never moves it; the Activity pages still list every request."
    ),
    columns=[
        "timestamp",
        "method",
        "path",
        "route",
        "status_code",
        "response_time_ms",
        "user",
        "api_token",
        "ip_address",
        "request_id",
    ],
    filterable=[
        "timestamp",
        "method",
        "path",
        "route",
        "status_code",
        "response_time_ms",
        "user",
        "api_token",
        "ip_address",
        "request_id",
    ],
)
def requests() -> QuerySet[RequestLog]:
    from .reads import mark_reads_log

    mark_reads_log()
    return RequestLog.objects.filter(reads_log=False).select_related("user", "api_token")
