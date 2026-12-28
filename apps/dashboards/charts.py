"""A small themed chart for a series you computed yourself (T1-2).

Dashboards chart *metrics*; this draws any list of ``(x, y)`` points: a pandas
result, a moving average, a forecast, a metric's trend. It renders server-side
as an inline SVG coloured only by theme tokens (``--primary``, ``--card-border``,
``--body-quiet-color``), so it reads right on every palette in light and dark,
needs no JavaScript (the CSP allows none inline) and carries its own text
alternative: a ``<title>`` summary and a visually hidden table of every point.

In a template::

    {% load dashboard_tags %}
    {% series_chart points label="Closing price" fmt="currency" kind="line" %}

``points`` is an iterable of ``(x, y)`` pairs, or of dicts with ``label``/``x``
and ``value``/``y`` (so ``metric_trend(...)["points"]`` works as it is). ``x``
is anything with a sensible ``str`` (a date shows as YYYY-MM-DD); ``y`` a number
or ``None`` (a gap in a line, no bar). Points are spaced evenly, in the order
given. ``kind`` is ``line`` (default) or ``bar``; ``fmt``/``unit`` format the
numbers as a metric's ``format``/``unit`` do.

From Python, :func:`series_chart_context` returns what the template draws, and
``render_to_string("dashboards/includes/series_chart.html", ctx)`` renders it.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from .metrics import _is_number, display_unit, format_value

#: The SVG's drawing box. The SVG stretches to its container's width
#: (``preserveAspectRatio="none"``); lines keep their stroke width regardless.
WIDTH = 600
#: Ceiling on the points drawn, so a long series can't make a page heavy.
MAX_POINTS = 500
KINDS = ("line", "bar")

_ids = itertools.count(1)


def _x_text(x: Any) -> str:
    if isinstance(x, datetime):
        return x.strftime("%Y-%m-%d %H:%M")
    if isinstance(x, date):
        return x.isoformat()
    return "" if x is None else str(x)


def _pair(point: Any) -> tuple[Any, Any]:
    if isinstance(point, dict):
        x = point.get("label", point.get("x"))
        y = point.get("value", point.get("y"))
        return x, y
    x, y = point
    return x, y


def _number(y: Any) -> Optional[float]:
    if isinstance(y, Decimal):
        y = float(y)
    if not _is_number(y) or y != y:  # NaN (pandas' missing value) is a gap too
        return None
    return float(y)


def series_chart_context(
    points: Iterable[Any],
    *,
    label: str = "",
    kind: str = "line",
    fmt: str = "number",
    unit: str = "",
    height: int = 120,
) -> dict[str, Any]:
    """What ``series_chart.html`` draws: geometry in the SVG's box, the
    summary sentence and the rows of the hidden table. Raises ``ValueError``
    for an unknown *kind* or a point that isn't an ``(x, y)`` pair."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    height = max(40, min(int(height), 600))
    try:
        pairs = [_pair(p) for p in itertools.islice(points or [], MAX_POINTS)]
    except (TypeError, ValueError) as exc:
        raise ValueError("points must be (x, y) pairs or dicts with label/value") from exc
    xs = [_x_text(x) for x, _y in pairs]
    ys = [_number(y) for _x, y in pairs]
    rows = [
        {"x": x, "y": y, "display": format_value(y, fmt, unit) if y is not None else "—"} for x, y in zip(xs, ys)
    ]
    trail = display_unit(fmt, unit)
    numbers = [y for y in ys if y is not None]
    out: dict[str, Any] = {
        "id": f"series-chart-{next(_ids)}",
        "label": label,
        "kind": kind,
        "width": WIDTH,
        "height": height,
        "rows": rows,
        "unit": trail,
        "empty": not numbers,
        "lines": [],
        "bars": [],
        "baseline": None,
    }
    if not numbers:
        out["summary"] = f"{label or 'Chart'}: no data."
        return out
    lo, hi = min(numbers), max(numbers)
    if kind == "bar":
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if lo == hi:  # a flat series sits mid-height
        lo, hi = lo - 1, hi + 1
    pad = 4
    usable = height - 2 * pad

    def y_at(v: float) -> float:
        return round(pad + (hi - v) / (hi - lo) * usable, 2)

    n = len(rows)
    if kind == "line":
        step = WIDTH / (n - 1) if n > 1 else 0
        run: list[str] = []
        for i, y in enumerate(ys):
            if y is None:
                if run:
                    out["lines"].append(" ".join(run))
                run = []
                continue
            x = round(i * step if n > 1 else WIDTH / 2, 2)
            run.append(f"{x},{y_at(y)}")
        if run:
            out["lines"].append(" ".join(run))
        # A lone point between gaps is a zero-length line: give it a stub to show.
        out["lines"] = [seg if " " in seg else f"{seg} {seg}" for seg in out["lines"]]
    else:
        slot = WIDTH / n
        zero = y_at(0.0)
        out["baseline"] = zero
        for i, (r, y) in enumerate(zip(rows, ys)):
            if y is None:
                continue
            top = y_at(y)
            out["bars"].append(
                {
                    "x": round(i * slot + slot * 0.1, 2),
                    "y": min(top, zero),
                    "w": round(slot * 0.8, 2),
                    "h": max(round(abs(zero - top), 2), 0.5),
                    "title": f"{r['x']}: {r['display']}{' ' + trail if trail else ''}",
                }
            )
    shown = [r for r, y in zip(rows, ys) if y is not None]
    tail = f" {trail}" if trail else ""
    low = format_value(min(numbers), fmt, unit)
    high = format_value(max(numbers), fmt, unit)
    out["low"], out["high"] = f"{low}{tail}", f"{high}{tail}"
    out["last"] = f"{shown[-1]['display']}{tail}"
    out["first_x"], out["last_x"] = xs[0], xs[-1]
    out["summary"] = (
        f"{label or 'Chart'}: {len(rows)} point{'s' if len(rows) != 1 else ''} from {xs[0]} to "
        f"{xs[-1]}; low {low}{tail}, high {high}{tail}, last {shown[-1]['display']}{tail}."
    )
    return out
