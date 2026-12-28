"""Structured JSON logging and request-scoped log context.

Two pieces, wired together in ``config/settings/*``:

``RequestContextFilter``
    Injects the current request ID (and trace ID, when one is bound) onto
    every :class:`logging.LogRecord` that reaches a handler. Attach it to
    *handlers*, not loggers — a handler filter sees records propagated up
    from child loggers, a logger filter does not.

``JSONFormatter`` / ``TextFormatter``
    Render a record for production (one JSON object per line) or for a
    development console (human-readable, with the request ID appended when
    there is one).

The context itself lives in :mod:`contextvars`, so it is correct under
threaded WSGI, ASGI, and background tasks without any thread-local
bookkeeping at the call sites. ``RequestIDMiddleware`` binds the request ID;
:func:`bind_trace_id` is the seam for multi-step work (agent runs, pipelines)
that wants every log line it emits stitched to one trace.

**Nothing here may import Django.** ``dictConfig`` runs during
``django.setup()``, before the app registry is populated, so this module is
imported earlier than models or settings can safely be touched.

Why not a ``%``-style format string with ``"message": "%(message)s"``? Because
it produces invalid JSON the moment a message contains a quote, a backslash, or
a newline — and every ``logger.exception()`` call appends a multi-line
traceback *after* the closing brace. It also silently discards ``extra={...}``
fields. Formatting through :func:`json.dumps` fixes all three.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import unicodedata
from typing import Any

from .redaction import redact_path, redact_text

__all__ = [
    "JSONFormatter",
    "TextFormatter",
    "RequestContextFilter",
    "bind_request_id",
    "bind_trace_id",
    "CONTROL_CHARS_RE",
    "escape_control_chars",
    "has_control_chars",
    "has_control_or_format_chars",
    "clean_display_text",
    "extract_extra",
    "get_request_id",
    "get_trace_id",
    "json_default",
    "safe_message",
]

# Cap on the rendered form of a value that json.dumps() can't encode natively
# (see json_default below). Without a bound, one hostile object's repr() could
# dwarf everything else in the record.
MAX_UNSERIALIZABLE_REPR_CHARS = 2000


def json_default(value: Any) -> str:
    """Render a value ``json.dumps`` can't encode natively, for its ``default=`` hook.

    ``repr()`` rather than ``str()``: for a ``datetime``, that's the difference
    between ``'2026-08-16 12:00:00'`` (indistinguishable from a plain string
    once it's in a JSON field) and ``'datetime.datetime(2026, 8, 16, 12, 0, 0)'``
    (unambiguous — tells you it was never a string to begin with). Truncated so
    a single oversized object can't blow up a log line or a database row.

    ``repr(value)`` itself can raise — any ``__repr__`` that does real work
    (formats internal state, walks a data structure) can fail, and a
    hand-written recursive ``__repr__`` raises ``RecursionError``. Guarded here
    so one poisoned value in ``extra`` degrades to a placeholder for *that
    field only*, instead of raising back out of ``json.dumps`` and costing the
    caller the whole payload.
    """
    try:
        text = repr(value)
    except Exception as exc:  # pragma: no cover - defensive
        return f"<{type(value).__name__} repr() raised: {exc!r}>"
    if len(text) > MAX_UNSERIALIZABLE_REPR_CHARS:
        text = text[:MAX_UNSERIALIZABLE_REPR_CHARS] + "...(truncated)"
    return text


# ---------------------------------------------------------------------------
# Request-scoped context
# ---------------------------------------------------------------------------

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("smallstack_request_id", default="")
_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("smallstack_trace_id", default="")


def bind_request_id(request_id: str) -> contextvars.Token[str]:
    """Bind the request ID for the current context.

    Returns the token the caller MUST pass to ``_request_id.reset()`` in a
    ``finally`` block — WSGI worker threads are reused, and an unreset value
    would leak into the next request handled by that thread.
    """
    return _request_id.set(request_id or "")


def bind_trace_id(trace_id: str) -> contextvars.Token[str]:
    """Bind a trace ID so every log line from this unit of work shares it.

    Use around any multi-step operation whose log lines you want to read back
    as one story — a scheduled job, a webhook delivery chain, an agent run::

        token = bind_trace_id(f"trace_{uuid.uuid4().hex}")
        try:
            ...
        finally:
            reset_trace_id(token)

    Returns the reset token, same contract as :func:`bind_request_id`.
    """
    return _trace_id.set(trace_id or "")


def reset_request_id(token: contextvars.Token[str]) -> None:
    """Restore the request ID bound before ``token`` was issued."""
    _request_id.reset(token)


def reset_trace_id(token: contextvars.Token[str]) -> None:
    """Restore the trace ID bound before ``token`` was issued."""
    _trace_id.reset(token)


def get_request_id() -> str:
    """Return the request ID bound to the current context, or ``""``."""
    return _request_id.get()


def get_trace_id() -> str:
    """Return the trace ID bound to the current context, or ``""``."""
    return _trace_id.get()


class RequestContextFilter(logging.Filter):
    """Copy the bound request/trace IDs onto each record.

    Always returns ``True`` — this filter enriches records, it never drops
    them. Attach it to a handler so it also sees records that propagated up
    from child loggers.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # Don't clobber an explicit extra={"request_id": ...} from a call site.
        if not getattr(record, "request_id", ""):
            # The contextvar is empty for Django's own auto-logged 4xx/5xx access
            # lines: BaseHandler.get_response() calls log_response(...,
            # request=request) *after* _middleware_chain(request) returns, i.e.
            # after RequestIDMiddleware's `finally: reset_request_id(token)` has
            # already fired. log_response's `request=request` kwarg lands on
            # record.request, though — untouched by the contextvar reset — so
            # fall back to reading the ID back off it.
            record.request_id = _request_id.get() or self._request_id_from_record(record)
        if not getattr(record, "trace_id", ""):
            record.trace_id = _trace_id.get()
        return True

    @staticmethod
    def _request_id_from_record(record: logging.LogRecord) -> str:
        """Best-effort fallback: read ``.id`` off ``record.request``.

        Defensive at every step — ``record.request`` may be absent (most
        records never carry one), may not actually be an ``HttpRequest`` (a
        call site could pass anything via ``extra={"request": ...}``), and
        its ``.id`` may not be a string. A logging filter must never raise:
        that would drop the very record it's trying to enrich.
        """
        try:
            request = getattr(record, "request", None)
            if request is None:
                return ""
            request_id = getattr(request, "id", "")
            return request_id if isinstance(request_id, str) else ""
        except Exception:  # pragma: no cover - defensive, filter must never raise
            return ""


# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------

# Attributes the logging module itself puts on every record. Anything on a
# record that is NOT in this set (and not one of ours) arrived via
# ``extra={...}`` at the call site and belongs in the output.
_STANDARD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)

# Attributes RequestContextFilter adds — promoted to top-level fields, so they
# must not be swept up again as "extra".
_CONTEXT_ATTRS = frozenset({"request_id", "trace_id"})


#: The characters a value taken from a request must not carry into a log line,
#: a token name or a redirect: what ends or rewrites a line (the C0 and C1
#: controls, DEL, the Unicode line and paragraph separators U+2028/U+2029) and
#: what reorders it on screen (the bidirectional controls: U+061C, U+200E/F,
#: U+202A-U+202E, U+2066-U+2069, the "Trojan Source" set). The one definition:
#: the text formatter escapes them, and the OAuth endpoints and the login
#: ``client`` refuse them (evaluation 56, G6-4, H1-7).
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def has_control_chars(text: str) -> bool:
    """Whether *text* holds a character of :data:`CONTROL_CHARS_RE`."""
    return CONTROL_CHARS_RE.search(text) is not None


#: Characters that draw nothing but aren't format characters (Cf), so a
#: category check misses them: the Hangul fillers, the Braille blank, the
#: combining grapheme joiner, and the Mongolian and Khmer invisible marks. A
#: name holding one looks exactly like the name without it (evaluation 56, H4-1).
#: The variation selectors (U+FE00-FE0F) stay out: an emoji needs U+FE0F.
INVISIBLE_CHARS = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180e\u180f\u2800\u3164\uffa0")


def _invisible(ch: str) -> bool:
    return unicodedata.category(ch) == "Cf" or ch in INVISIBLE_CHARS


def has_control_or_format_chars(text: str) -> bool:
    """Whether *text* holds a control character (:data:`CONTROL_CHARS_RE`) or
    an invisible format character (Unicode category Cf: the zero-width space
    and joiners, the BOM, soft hyphen, the tag characters U+E0000-U+E007F, …)
    or one of :data:`INVISIBLE_CHARS` (the Hangul fillers, the Braille blank, …).

    For an identifier taken from a request and shown to people (an OAuth
    ``client_id`` becomes a token's name, a login's ``client``): two values
    that look the same must be the same (evaluation 56, H3-3). The log
    formatter escapes only :data:`CONTROL_CHARS_RE`; format characters don't
    break a line."""
    return has_control_chars(text) or any(_invisible(ch) for ch in text)


#: Format characters a name in some scripts needs: the zero-width non-joiner
#: (Persian, Indic) and joiner (also emoji sequences). Kept by
#: :func:`clean_display_text`.
_NAME_JOINERS = frozenset("\u200c\u200d")


def clean_display_text(text: str, max_length: int) -> str:
    """*text* made fit to store as a name shown to people: control characters
    (:data:`CONTROL_CHARS_RE`) and format characters (Cf, but the joiners in
    :data:`_NAME_JOINERS`) removed, runs of space made one, and at most
    *max_length* characters (evaluation 56, H3-4)."""
    kept = "".join(
        " " if ch in "\t\n\r\v\f" else ch
        for ch in unicodedata.normalize("NFC", text)
        if ch in "\t\n\r\v\f"
        or ch in _NAME_JOINERS
        or not (CONTROL_CHARS_RE.match(ch) or _invisible(ch))
    )
    return " ".join(kept.split())[:max_length].rstrip()


def escape_control_chars(text: str) -> str:
    """``text`` with each control character (:data:`CONTROL_CHARS_RE`) written
    as its escape (``\\n``, ``\\x00``, ``\\u2028``, ``\\u202e``), so one log
    message stays on one line, in its order, however the values interpolated
    into it were made. Printable text, non-ASCII letters included, is left as
    it is."""
    return CONTROL_CHARS_RE.sub(lambda m: repr(m.group())[1:-1], text)


def safe_message(record: logging.LogRecord) -> str:
    """Interpolate the record's message, surviving a bad call site.

    ``logger.info("%d items", "seven")`` raises inside ``getMessage()``. A
    formatter that propagates that loses the log line entirely — and the line
    is usually the clue you need. Degrade to the raw template plus the args.

    One-time credentials in the text (a reset or invite link's token, a
    ``?token=`` query value) are replaced by ``***``: ``django.request`` and
    ``django.security.csrf`` log the request path, and the log reaches the
    staff log viewer (G3-1).
    """
    try:
        return redact_text(record.getMessage())
    except Exception as exc:  # pragma: no cover - defensive
        return redact_text(f"<unformattable log message: {exc!r} msg={record.msg!r} args={record.args!r}>")


def extract_extra(record: logging.LogRecord) -> dict[str, Any]:
    """Return the ``extra={...}`` fields a call site attached to ``record``.

    Anything on the record that isn't a logging built-in and isn't one of the
    IDs :class:`RequestContextFilter` injects arrived via ``extra``. Private
    attributes (``_foo``) are treated as internal bookkeeping and skipped.
    """
    return {
        key: _redact_request(value)
        for key, value in record.__dict__.items()
        if key not in _STANDARD_ATTRS and key not in _CONTEXT_ATTRS and not key.startswith("_")
    }


def _redact_request(value: Any) -> Any:
    """Reduce an ``HttpRequest`` in ``extra`` to its method and path.

    Django's ``log_response`` attaches the request object to every
    ``django.request`` record, and its ``repr()`` carries the full query
    string — so a feed URL's ``?token=<raw key>`` was written verbatim into
    JSON log lines and the ``LogRecord.extra`` column on any 4xx/5xx. The path
    is what's useful for debugging; the query is where credentials ride.
 Duck-typed so this module never imports Django's
    HTTP machinery.
    """
    if hasattr(value, "method") and hasattr(value, "path") and hasattr(value, "GET"):
        try:
            return f"<{type(value).__name__}: {value.method} {redact_path(value.path)!r}>"
        except Exception:  # pragma: no cover - defensive
            return f"<{type(value).__name__}>"
    if isinstance(value, str):
        return redact_text(value)
    return value


class JSONFormatter(logging.Formatter):
    """Render each record as a single valid JSON object on one line.

    Emits ``time``, ``level``, ``name``, ``module``, ``func``, ``line`` and
    ``message`` always; ``request_id`` / ``trace_id`` when bound; ``exc_type``
    and ``exc`` when the record carries an exception; ``stack`` for
    ``stack_info=True``; and an ``extra`` object holding any ``extra={...}``
    fields from the call site.

    Timestamps are ISO-8601 in UTC (``2026-08-16T14:23:01.123Z``) regardless of
    the container's timezone, so lines from different hosts sort correctly.

    ``ensure_ascii`` defaults to ``True`` so output is pure ASCII and can never
    raise ``UnicodeEncodeError`` on a stream with a non-UTF-8 encoding. JSON
    parsers decode the ``\\uXXXX`` escapes back to the original text, so
    collectors see the real string. Pass ``ensure_ascii=False`` if you read raw
    container logs by eye and know the stream is UTF-8.
    """

    def __init__(self, *, datefmt: str | None = None, ensure_ascii: bool = True) -> None:
        super().__init__(datefmt=datefmt)
        self.ensure_ascii = ensure_ascii

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        """Render the record's timestamp as ISO-8601 in UTC.

        Overridden rather than setting ``Formatter.converter``: this is
        explicit about the format, and it always resolves against UTC, so the
        container's timezone can't change the output.
        """
        utc = time.gmtime(record.created)
        if datefmt:
            return time.strftime(datefmt, utc)
        return f"{time.strftime('%Y-%m-%dT%H:%M:%S', utc)}.{int(record.msecs):03d}Z"

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "time": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "name": record.name,
            "module": record.module,
            "func": record.funcName,
            "line": record.lineno,
            "message": safe_message(record),
        }

        for key in ("request_id", "trace_id"):
            value = getattr(record, key, "")
            if value:
                payload[key] = value

        if record.exc_info and record.exc_info[0] is not None:
            payload["exc_type"] = record.exc_info[0].__name__
            # Reuse the cached text when another handler already rendered it;
            # formatException() is not cheap and every handler sees the record.
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
            payload["exc"] = redact_text(record.exc_text)
        elif record.exc_text:
            payload["exc"] = redact_text(record.exc_text)

        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)

        extra = extract_extra(record)
        if extra:
            payload["extra"] = extra

        try:
            return json.dumps(payload, default=json_default, ensure_ascii=self.ensure_ascii)
        except Exception as exc:  # pragma: no cover - defensive
            # A log formatter must never raise: a handler exception here would
            # be swallowed by logging and the line lost. Fall back to a minimal
            # object that is guaranteed serializable.
            return json.dumps(
                {
                    "time": payload["time"],
                    "level": record.levelname,
                    "name": record.name,
                    "message": payload["message"],
                    "log_format_error": repr(exc),
                },
                default=str,
            )


class TextFormatter(logging.Formatter):
    """Human-readable console output that carries the request ID.

    Renders like the stdlib formatter, then appends ``request_id=...`` /
    ``trace_id=...`` at the end of the line when they are bound. Putting them
    last keeps the left edge scannable while still letting you correlate a
    console line to an ``X-Request-ID`` from the browser's network tab.
    """

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802 - logging.Formatter's name
        # The message is escaped, not the traceback the base class appends
        # after it: a value logged from a request (an OAuth client_id, a
        # header) that carries a newline would otherwise start a second,
        # forged line in the console log (evaluation 56, G6-4). The JSON
        # formatter is already safe, since json.dumps escapes it.
        record.message = escape_control_chars(record.message)
        return super().formatMessage(record)

    def format(self, record: logging.LogRecord) -> str:
        line = redact_text(super().format(record))
        # Escaped like the message: a call site's extra={"request_id": …} or a
        # bound trace id is as untrusted as a logged value (H1-2).
        suffix = " ".join(
            f"{key}={escape_control_chars(str(getattr(record, key)))}"
            for key in ("request_id", "trace_id")
            if getattr(record, key, "")
        )
        return f"{line} {suffix}" if suffix else line
