"""``manage.py dashboards_filter_changes``: the stored filters whose count the
0.35 date rules change, each with its row count before and after.

0.35 made a date without a time mean its whole day on every comparison, and
``is empty`` on a text column also match ``""`` (see ``UPGRADING.md``). A
stored filter that compares a datetime column with a bare date (``=``, ``!=``,
``>``, ``<=``), uses ``between`` on a date column or with a date or time at
its high end, or asks whether a text column is empty may now count different
rows. This walks every saved metric, saved card (Component) and dashboard
cell with a filter of its own, counts its rows under the old rules and the new,
and prints each one that differs::

    metric open_overdue (tickets): Due between 2026-01-01 and 2026-01-31: 41 → 44 rows

The counts are over every row the dataset holds (no viewer, no period), in the
site's time zone. Nothing is changed. ``--all`` prints the unchanged ones too.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

from django.core.management.base import BaseCommand, CommandParser

_DAY = re.compile(r"^\s*\d{4}-\d{2}-\d{2}\s*$")


def _is_day(value: Any) -> bool:
    return isinstance(value, str) and _DAY.match(value) is not None


def legacy_tree(tree: Any, types: dict[str, str]) -> Any:
    """*tree* rewritten so that, compiled under the current rules with no text
    columns, it selects what 0.34.1 selected: a bare date on a datetime column
    meant its midnight (``=`` / ``!=`` / ``>`` / ``<=``), and ``between`` on
    any date column stopped before its high end."""
    if isinstance(tree, list):
        return [legacy_tree(child, types) for child in tree]
    if not isinstance(tree, dict):
        return tree
    if "field" not in tree:
        return {key: legacy_tree(child, types) for key, child in tree.items()}
    from apps.datasets.filter_tree import normalize_op

    typ = types.get(str(tree.get("field")), "")
    op = normalize_op(tree.get("op"))
    value = tree.get("value")
    if typ in ("date", "datetime") and op == "between":
        field = tree["field"]
        return {
            "and": [
                {"field": field, "op": ">=", "value": value},
                {"field": field, "op": "<", "value": tree.get("value2")},
            ]
        }
    if typ == "datetime" and op in ("=", "!=", ">", "<=") and _is_day(value):
        return {**tree, "value": f"{str(value).strip()}T00:00"}
    return tree


def stored_filters() -> Iterator[tuple[str, str, str, Any]]:
    """``(kind, name, dataset, tree)`` for every stored filter over a dataset:
    metrics, saved cards and dashboard cells with a source of their own."""
    from apps.dashboards.models import Component, Dashboard, Metric

    for m in Metric.objects.exclude(dataset="").order_by("key"):
        if not m.is_manual and not m.is_rate:
            yield "metric", m.key, m.dataset, m.filter_tree
    for c in Component.objects.exclude(dataset="").order_by("key"):
        yield "card", c.key, c.dataset, c.filter_tree
    for d in Dashboard.objects.order_by("slug"):
        for cell in d.layout or []:
            # A cell placed from a saved card carries its copy; the card is listed above.
            if isinstance(cell, dict) and cell.get("dataset") and not cell.get("component"):
                yield "dashboard cell", f"{d.slug}#{cell.get('id', '?')}", str(cell["dataset"]), cell.get("filter_tree")


def legacy_error(tree: Any, types: dict[str, str]) -> str | None:
    """Why 0.34.1 couldn't count *tree*, or None. It made a datetime value
    aware in the site's zone and handed it to the database as UTC, so a value
    at the calendar's edge (``9999-12-31T23:59`` west of UTC) overflowed and
    the card showed an error; the current rules clamp it and count."""
    from datetime import date, datetime
    from datetime import timezone as dt_timezone

    from django.utils import timezone

    from apps.datasets.dateranges import filter_timezone

    def walk(node: Any) -> str | None:
        if isinstance(node, list):
            return next((r for r in (walk(c) for c in node) if r), None)
        if not isinstance(node, dict):
            return None
        if "field" not in node:
            return next((r for r in (walk(c) for c in node.values()) if r), None)
        if types.get(str(node.get("field"))) != "datetime":
            return None
        for raw in (node.get("value"), node.get("value2")):
            if not isinstance(raw, str) or not raw.strip():
                continue
            text = raw.strip()
            try:
                parsed: datetime = (
                    datetime.fromisoformat(text)
                    if ("T" in text or " " in text)
                    else datetime.combine(date.fromisoformat(text), datetime.min.time())
                )
            except ValueError:
                continue
            try:
                aware = parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed, filter_timezone())
                aware.astimezone(dt_timezone.utc)
            except (OverflowError, ValueError) as exc:
                return f"{type(exc).__name__}: {exc}"
        return None

    return walk(tree)


def counts(dataset: str, tree: Any) -> tuple[int | str, int | str] | str:
    """``(old, new)`` row counts for *tree* over *dataset*, or why it can't be
    counted at all. Either count may instead be the reason it can't be
    evaluated (a value past the calendar, a database error): one bad filter is
    reported on its own line and never stops the listing."""
    from apps.datasets.core import get_dataset
    from apps.datasets.filter_tree import FilterTreeError, compile_filter_tree, is_empty

    ds = get_dataset(dataset)
    if ds is None:
        return f"no dataset {dataset!r}"
    if is_empty(tree):
        return 0, 0
    try:
        types = ds.filter_column_types()
        new: int | str = ds.queryset(None, filter_tree=tree).count()
    except (FilterTreeError, ValueError) as exc:
        return f"can't be applied: {exc}"
    except Exception as exc:  # noqa: BLE001 — name it, keep listing the rest
        return f"can't be evaluated: {type(exc).__name__}: {exc}"
    failed = legacy_error(tree, types)
    if failed is not None:
        return f"an error ({failed})", new
    try:
        old_q = compile_filter_tree(legacy_tree(tree, types), columns=types, filterable=set(types), text_columns=set())
        base = ds._queryset(None)
        old: int | str = (base.filter(old_q) if old_q is not None else base).count()
    except Exception as exc:  # noqa: BLE001 — 0.34.1 couldn't count it either
        # The 0.34.1 reading of a value the old rules couldn't coerce (a duration
        # given as text, a related row by name) raises here as it did there: the
        # card showed an error. That's a change to report, not a filter to fix.
        old = f"an error ({type(exc).__name__}: {exc})"
    return old, new


class Command(BaseCommand):
    help = "List the stored dashboard filters whose row count the 0.35 date rules change (old → new). Changes nothing."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--all", action="store_true", help="Also list the filters whose count is unchanged.")

    def handle(self, *args: Any, **options: Any) -> None:
        from apps.datasets.core import get_dataset
        from apps.datasets.filter_tree import describe_filter_tree

        checked = changed = refused = 0
        for kind, name, dataset, tree in stored_filters():
            checked += 1
            result = counts(dataset, tree)
            try:
                ds = get_dataset(dataset)
                reading = describe_filter_tree(tree, ds.column_labels() if ds else {})
            except Exception:  # noqa: BLE001 — the reading is cosmetic here
                reading = "(unreadable filter)"
            head = f"{kind} {name} ({dataset}): {reading}"
            if isinstance(result, str):
                refused += 1
                self.stdout.write(f"{head}: {result}")
                continue
            old, new = result
            if old != new:
                changed += 1
                self.stdout.write(f"{head}: {old} → {new} rows")
            elif options["all"]:
                self.stdout.write(f"{head}: {new} rows, unchanged")
        summary = f"{checked} stored filter(s) checked, {changed} count differently under the 0.35 rules"
        if refused:
            summary += f", {refused} can't be applied or evaluated: fix those filters (see UPGRADING.md)"
        self.stdout.write(summary + ".")
