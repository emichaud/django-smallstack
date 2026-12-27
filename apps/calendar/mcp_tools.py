"""MCP tools: discover calendars and pull a window of events.

Two site-level tools, mirroring ``list_datasets`` / ``query_dataset_*`` but
flattened — an agent asks "what's on the calendar between these dates?" far
more often than it asks about one dataset's time axis:

- ``list_calendars`` — the calendars the token's user may see.
- ``calendar_events`` — merged, normalised events for a list of calendars and
  an ISO date window (``end`` exclusive; defaults to the current month).

Access follows the page: any authenticated token may call them, and each
calendar's own ``access`` level decides whether it is visible to that user. A
staff calendar requested by a non-staff token is reported as unknown.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Annotated, Any, TypedDict

from django.http import HttpRequest, QueryDict

from apps.mcp.server import ToolError, tool_error

from .core import CalendarEventRow, CalendarInfo

logger = logging.getLogger(__name__)


# Result shapes. Each tool's outputSchema is derived from its success type
# (``apps.mcp.typed_output``); a refusal is a ``ToolError``, sent as text only.


class CalendarList(TypedDict):
    results: list[CalendarInfo]


class CalendarEventsResult(TypedDict):
    start: Annotated[str, "ISO date, inclusive."]
    end: Annotated[str, "ISO date, exclusive."]
    calendars: list[str]
    counts: Annotated[dict[str, int], "Events found per calendar key."]
    total: Annotated[int, "Events in the window, before limit."]
    count: Annotated[int, "Events returned (total capped at limit)."]
    results: list[CalendarEventRow]


class SkipDateResult(TypedDict):
    id: int
    skip_dates: Annotated[list[str], "The event's skipped dates, YYYY-MM-DD, sorted."]


def _skip_date_handler(args: dict[str, Any]) -> SkipDateResult | ToolError:
    from datetime import date

    from apps.mcp.server import current_context

    from .datasets import visible_events
    from .recurrence import skip_problem

    user = getattr(current_context(), "user", None)
    try:
        # calendar_events names a repeating date "<id>-<yyyymmdd>": take that too.
        event = visible_events(user).filter(pk=int(str(args.get("id") or 0).split("-")[0])).first()
    except (TypeError, ValueError):
        event = None
    if event is None:
        return tool_error("not_found", f"no event {args.get('id')!r}")
    if not (getattr(user, "is_staff", False) or event.created_by_id == getattr(user, "pk", None)):
        return tool_error("not_permitted", "only its author or staff can change this event")
    try:
        day = date.fromisoformat(str(args.get("date") or ""))
    except ValueError:
        return tool_error("invalid_argument", "date must be YYYY-MM-DD")
    restore = bool(args.get("restore"))
    problem = skip_problem(event, day, restore)
    if problem:
        return tool_error("invalid_argument", problem)
    event.set_skipped(day, not restore)
    return {"id": event.pk, "skip_dates": event.skip_dates}


def _fake_request(user: Any) -> HttpRequest:
    req = HttpRequest()
    req.method = "GET"
    req.user = user
    req.GET = QueryDict("", mutable=False)
    req.META = {}
    return req


def _list_calendars_handler(args: dict[str, Any]) -> CalendarList:
    from apps.mcp.server import current_context

    from .core import list_calendars

    ctx = current_context()
    return {"results": list_calendars(getattr(ctx, "user", None))}


def _calendar_events_handler(args: dict[str, Any]) -> CalendarEventsResult | ToolError:
    from django.utils import timezone

    from apps.mcp.server import current_context

    from .api import max_window_days
    from .core import collect_events, month_bounds, resolve_keys

    ctx = current_context()
    user = getattr(ctx, "user", None)
    keys = args.get("calendars") or []
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split(",") if k.strip()]
    if not keys:
        return tool_error("invalid_argument", "calendars is required — use list_calendars to find keys")
    cals, rejected = resolve_keys([str(k) for k in keys], user)
    if rejected:
        return tool_error("not_found", f"unknown calendar(s): {', '.join(rejected)}")

    today = timezone.localdate()
    lower, upper = month_bounds(today)
    try:
        if args.get("start"):
            lower = date.fromisoformat(str(args["start"]))
            upper = lower + timedelta(days=31)
        if args.get("end"):
            upper = date.fromisoformat(str(args["end"]))
    except ValueError as exc:
        return tool_error("invalid_argument", f"bad date: {exc}")
    if upper <= lower:
        return tool_error("invalid_argument", "end must be after start")
    if (upper - lower).days > max_window_days():
        return tool_error("invalid_argument", f"window exceeds {max_window_days()} days")

    limit = args.get("limit") or 200
    events, counts, capped = collect_events(cals, lower, upper, _fake_request(user), limit=None)
    rows = [ev.as_dict() for ev in events]
    return {
        "start": lower.isoformat(),
        "end": upper.isoformat(),
        "calendars": [c.key for c in cals],
        "counts": counts,
        "total": len(rows),
        "count": min(len(rows), int(limit)),
        "results": rows[: int(limit)],
    }


def register_calendar_tools() -> int:
    """Register the two tools. No-op when ``apps.mcp`` is unavailable."""
    try:
        from apps.mcp.server import tool
        from apps.smallstack.token_groups import needs

        from .core import may_view_any
    except Exception:
        logger.info("apps.mcp not available — skipping calendar MCP tools")
        return 0

    count = 0
    try:
        tool(
            "list_calendars",
            (
                "List the calendars (datasets with a date axis) this site offers you: "
                "{key, label, description, start, end, ranged}. Pass keys to calendar_events."
            ),
            {"type": "object", "properties": {}, "additionalProperties": False},
            limited_gate=may_view_any,
            requires_access="readonly",
        )(_list_calendars_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register list_calendars MCP tool")

    try:
        tool(
            "calendar_events",
            (
                "Events from one or more calendars in a date window, merged and sorted by start. "
                "Each event: {calendar, id, title, subtitle, start, end, all_day, status, url}. "
                "Dates are ISO; end is exclusive; the default window is the current month."
            ),
            {
                "type": "object",
                "properties": {
                    "calendars": {
                        "type": ["array", "string"],
                        "items": {"type": "string"},
                        "description": "Calendar keys from list_calendars: a list, or one string of keys "
                        "separated by commas.",
                    },
                    "start": {"type": "string", "description": "ISO date (inclusive)."},
                    "end": {"type": "string", "description": "ISO date (exclusive)."},
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "default": 200,
                        "description": "Max events to return.",
                    },
                },
                "required": ["calendars"],
                "additionalProperties": False,
            },
            limited_gate=may_view_any,
            requires_access="readonly",
        )(_calendar_events_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register calendar_events MCP tool")

    try:
        tool(
            "event_skip_date",
            "Take one date out of a repeating event, or put it back with restore. Other dates are unchanged.",
            {
                "type": "object",
                "properties": {
                    "id": {
                        "type": ["integer", "string"],
                        "description": "The event's id, or the '<id>-<yyyymmdd>' calendar_events gives for a date.",
                    },
                    "date": {"type": "string", "description": "The date, YYYY-MM-DD."},
                    "restore": {"type": "boolean", "description": "Put a skipped date back."},
                },
                "required": ["id", "date"],
                "additionalProperties": False,
            },
            limited_gate=needs("smallstack_calendar.change_event"),
            write=True,
        )(_skip_date_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register event_skip_date MCP tool")
    return count
