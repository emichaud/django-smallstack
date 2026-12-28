"""This period against the one before — the one comparison every surface shows.

- :func:`compare_with_previous` — a metric's change from the previous period,
  for the metric page, dashboard cards, lists, ``metric_value`` (MCP) and the
  REST value route
- :func:`compare_groups` — the same, per group, for a grouped card
- :func:`delta` — two results → ``{dir, text}``; the report compares its own
  columns with it

Neutral on purpose: whether up is good depends on the metric, so the result
carries a direction, never a good/bad state.

A number shown as a percentage (``format="percent"``, a rate most often) changes
in **points**: 2.8% → 3.4% reads "0.6 pts", not "21%", which reads as points and
is three times too big (OPS54). Every other format changes relatively ("21%").
``by`` says which: ``"points"`` or ``"percent"``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from django.http import HttpRequest

from .metrics import MetricResult, evaluate, group_value_map
from .periods import PREVIOUS_PERIOD, comparison_target

if TYPE_CHECKING:
    from .models import Metric


def delta(
    current: Optional[MetricResult], previous: Optional[MetricResult], against: str, fmt: str = "number"
) -> dict[str, Any] | None:
    """The change from *previous* to *current* as ``{dir, text, by}`` — ``dir`` is
    ``up`` / ``down`` / ``flat``, ``by`` is ``points`` for a percentage (*fmt*
    ``percent``) and ``percent`` otherwise — or None when either side has no number."""
    if current is None or previous is None or not (current.ok and previous.ok):
        return None
    a, b = current.value, previous.value
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or isinstance(a, bool):
        return None
    by = "points" if fmt == "percent" else "percent"
    if a == b:
        return {"dir": "flat", "text": f"No change vs {against}", "by": by}
    if by == "points":
        points = round(float(a) - float(b), 1)
        if not points:
            return {"dir": "up" if a > b else "down", "text": f"Under 0.1 pts vs {against}", "by": by}
        unit = "pt" if abs(points) == 1 else "pts"
        return {"dir": "up" if points > 0 else "down", "text": f"{abs(points):.1f} {unit} vs {against}", "by": by}
    if b == 0:
        return {"dir": "up", "text": f"Up from 0 in {against}", "by": by}
    pct = (a - b) / abs(b) * 100
    shown = f"{abs(pct):.0f}%" if abs(pct) >= 1 else f"{abs(pct):.1f}%"
    return {"dir": "up" if pct > 0 else "down", "text": f"{shown} vs {against}", "by": by}


def compare_with_previous(
    metric: "Metric",
    request: HttpRequest,
    period: Optional[str],
    result: Optional[MetricResult],
    fmt: Optional[str] = None,
) -> dict[str, Any] | None:
    """*metric*'s change from the period before *period* — ``{dir, text, by,
    previous, unit}`` (``previous`` is the earlier value, formatted) or None.
    *fmt* is the format the number is shown in (a card's own), else the metric's.

    None for a period without a natural predecessor (all time, a rolling
    window), a metric without a period field, or a *result* that didn't
    evaluate. Costs one more evaluation."""
    prev_key = PREVIOUS_PERIOD.get(period or "")
    if not prev_key or not metric.period_field or result is None or not result.ok:
        return None
    prev_result = evaluate(metric, request, period=prev_key)
    change = delta(result, prev_result, comparison_target(period, prev_key), fmt or metric.format)
    if not change:
        return None
    return {**change, "previous": prev_result.display, "unit": prev_result.unit}


def compare_groups(
    groups: list[dict[str, Any]],
    metric: "Metric",
    request: HttpRequest,
    period: Optional[str],
    dimension: str,
    fmt: Optional[str] = None,
) -> None:
    """Set ``g["change"] = {dir, short, text}`` on each of :func:`metrics.group_values`'
    *groups* — the group against the same group in the previous period (when
    *period* has one). ``short`` fits beside a group: "12%", "new", "same".

    "Other" is skipped: its membership is "everything not shown", which isn't
    the same set last period."""
    prev_key = PREVIOUS_PERIOD.get(period or "")
    if not prev_key or not metric.period_field or not groups:
        return
    previous = group_value_map(metric, request, dimension, prev_key)
    fmt = fmt or metric.format
    against = comparison_target(period, prev_key)
    for g in groups:
        if g.get("other"):
            continue
        change = delta(
            MetricResult(value=g.get("value"), display=""),
            MetricResult(value=previous.get(g.get("raw"), 0), display=""),
            against,
            fmt,
        )
        if change:
            if change["text"].startswith("Up from 0"):
                short = "new"
            elif change["dir"] == "flat":
                short = "same"
            else:
                short = change["text"].split(" vs ")[0]
            g["change"] = {"dir": change["dir"], "short": short, "text": change["text"]}
