"""A dashboard card's data as a table, for its menu's *Download data*.

Reads the card's :func:`boards.board_values` entry, the same values an agent
checks with ``dashboard_snapshot``, so the file and the snapshot can't
disagree: a one-number card's ``result``, a grouped card's ``groups``, a
chart's ``series``, a goal list's ``goals``, a calendar's ``events`` (with
its headings when the window is empty), a table's ``columns`` and ``rows``,
an info card's widget's ``rows`` (``DashboardWidget.get_rows``).
A card type of your own whose ``values``
hook returns a list of objects gets one row per object, one column per key.
A note (``markdown``) has no data, so :func:`card_table` returns None.

A table card's export is its rows (every page), not the page the hook
returns; the view sends it to the rows CSV.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any, Optional

Table = tuple[list[str], list[list[Any]]]


def card_table(entry: dict[str, Any]) -> Optional[Table]:
    """*entry* (one card of :func:`boards.board_values`) as ``(headers, rows)``,
    or None when the card draws no data (a note, an unknown type)."""
    if isinstance(entry.get("result"), dict):
        return _result(entry["result"])
    if isinstance(entry.get("groups"), list):
        return _groups(entry)
    if isinstance(entry.get("series"), list):
        return _series(entry["series"])
    if isinstance(entry.get("goals"), dict):
        return _goals(entry["goals"])
    if isinstance(entry.get("columns"), list) and isinstance(entry.get("rows"), list):
        return _table(entry)
    if entry.get("type") == "calendar" and isinstance(entry.get("events"), list):
        return _events(entry["events"])
    if isinstance(entry.get("rows"), list) and all(isinstance(r, dict) for r in entry["rows"]):
        # Rows as objects (an info card's widget, get_rows): their keys are the headings.
        return _objects(entry["rows"])
    for key, value in entry.items():
        # A card type's own shape: its first list of objects ({"events": [...]}).
        if key != "options" and isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            return _objects(value)
    return None


def _result(result: dict[str, Any]) -> Table:
    headers = ["Value", "Shown as", "Unit", "State", "Period"]
    keys = ("value", "display", "unit", "state", "period_label")
    return headers, [[result.get(k) for k in keys]]


def _groups(entry: dict[str, Any]) -> Table:
    groups: list[dict[str, Any]] = entry["groups"]
    with_percent = any("percent" in g for g in groups)
    dimension = entry.get("dimension") or (entry.get("options") or {}).get("dimension") or "Group"
    headers = [str(dimension), "Value", "Shown as", *(["Percent"] if with_percent else [])]
    rows = [
        [g.get("label"), g.get("value"), g.get("display"), *([g.get("percent")] if with_percent else [])]
        for g in groups
    ]
    total = entry.get("total")
    if isinstance(total, dict):
        rows.append(["Total", total.get("value"), total.get("display"), *([None] if with_percent else [])])
    return headers, rows


def _last_day(hi: Any) -> Any:
    """A bucket's ``hi`` is the day after it; the file says its last day."""
    try:
        return (date.fromisoformat(str(hi)) - timedelta(days=1)).isoformat()
    except ValueError:
        return hi


def _series(series: list[dict[str, Any]]) -> Table:
    headers = ["Period", "First day", "Last day", "Value", "Shown as", "Partial"]
    rows = [
        [
            p.get("label"),
            p.get("lo"),
            _last_day(p.get("hi")),
            p.get("value"),
            p.get("display"),
            "yes" if p.get("partial") else "",
        ]
        for p in series
    ]
    return headers, rows


def _goals(goals: dict[str, Any]) -> Table:
    headers = ["Section", "Goal", "Value", "Shown as", "Target", "Status"]
    rows = [
        [
            section.get("title") or "",
            goal.get("label"),
            goal.get("value"),
            goal.get("display"),
            goal.get("target"),
            goal.get("status_label") or goal.get("status"),
        ]
        for section in goals.get("sections") or []
        for goal in section.get("goals") or []
    ]
    return headers, rows


def _table(entry: dict[str, Any]) -> Table:
    headers = [str(c.get("label") or c.get("name")) for c in entry["columns"]]
    rows = [list(r) for r in entry["rows"]]
    if isinstance(entry.get("totals"), list):
        rows.append(list(entry["totals"]))
    return headers, rows


_EVENT_COLUMNS = (
    ("Calendar", "calendar_label"),
    ("Title", "title"),
    ("Subtitle", "subtitle"),
    ("Start", "start"),
    ("End", "end"),
    ("All day", "all_day"),
    ("Status", "status"),
    ("Cancelled", "cancelled"),
    ("Link", "url"),
)


def _events(events: list[dict[str, Any]]) -> Table:
    """A calendar's events, with its headings even when the window is empty."""
    return [h for h, _ in _EVENT_COLUMNS], [[e.get(k) for _, k in _EVENT_COLUMNS] for e in events]


def _cell(value: Any) -> Any:
    return json.dumps(value, default=str) if isinstance(value, (dict, list)) else value


def _objects(items: list[dict[str, Any]]) -> Table:
    headers: list[str] = []
    for item in items:
        headers.extend(k for k in item if k not in headers)
    return headers, [[_cell(item.get(k)) for k in headers] for item in items]
