"""Whether the request in flight read the request log's numbers (OPS26).

A metric over ``smallstack_requests`` read by a poll over MCP or REST would
count that poll, so "total requests" grew every time someone looked. The
middleware opens a marker for each request it records; the dataset function
flags it when it is read; the middleware stores the flag on the row as
``RequestLog.reads_log``, and the dataset leaves flagged rows out. The row is
still written, so the Activity pages and the admin keep the full log.

The marker is a mutable dict held in a ``ContextVar``, so a flag set inside a
sync view run in a worker thread under ASGI (which copies the context) still
reaches the middleware that owns the dict.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Optional

_marker: ContextVar[Optional[dict[str, bool]]] = ContextVar("activity_reads_log", default=None)


def open_marker() -> Token[Optional[dict[str, bool]]]:
    """Start watching the current request (the middleware)."""
    return _marker.set({})


def close_marker(token: Token[Optional[dict[str, bool]]]) -> bool:
    """Stop watching; whether the request read the log."""
    marker = _marker.get()
    _marker.reset(token)
    return bool(marker and marker.get("reads_log"))


def mark_reads_log() -> None:
    """Note that the request in flight reads the request log's numbers. A no-op
    outside a recorded request (a shell, a scheduled job)."""
    marker = _marker.get()
    if marker is not None:
        marker["reads_log"] = True
