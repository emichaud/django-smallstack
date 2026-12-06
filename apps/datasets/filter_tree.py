"""The filter tree — a stored, nested AND/OR filter over a dataset.

The flat ``filters={name: value}`` map is AND-only and query-param shaped; it
stays the right tool for a URL. A **filter tree** is the stored form: a small
JSON document a builder UI, an AI agent or a hand-edited text field produces,
saved on a metric/dashboard and compiled to a Django ``Q`` every time the value
is needed::

    {"and": [
        {"field": "status", "op": "=", "value": "open"},
        {"or": [
            {"field": "priority", "op": "in", "value": ["high", "urgent"]},
            {"field": "age_days", "op": ">", "value": 30}
        ]},
        {"field": "created_at", "op": "period", "value": "mtd"}
    ]}

Nodes are a branch (``{"and": [...]}`` / ``{"or": [...]}``, plus ``{"not": node}``)
or a leaf ``{"field", "op", "value", "value2"?}``. ``{}`` / ``None`` means "no
filter". Ops (``OPS``) are symbols with a few word aliases (``ALIASES``); the
operators a column offers depend on its type (``ops_for_type``), and
``period`` resolves a relative date (``dateranges.py``) at query time.

**Strict, not tolerant.** call_stats' original compiler dropped any leaf it
could not apply ("absent-not-error"). For a stored filter that is the worst
possible failure: a renamed column or a typo removes the condition and the KPI
quietly gets *bigger* — the fail-open shape SmallStack treats as top severity
(v0.21.11). Here every problem raises ``FilterTreeError`` with a path-addressed
message, so a bad filter is rejected when it is saved and surfaces as an error,
never as a wider number, when it is evaluated.

Ported from call_stats ``apps/datasets/core._tree_to_q``; DB-free apart from
building ``Q`` objects.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

from django.db.models import Q

from .dateranges import is_period, period_label, relative_dates

#: The value grammar of a filter tree (and of the flat ``<col>__gte``-style
#: lookups), in one paragraph an agent reads in a tool description, in
#: ``schema()["value_grammar"]`` and behind a date error. Keep it the single
#: source: the MCP tools that take a ``filter_tree``, ``describe_dataset`` and
#: the docs all quote it.
FILTER_GRAMMAR_DOC = (
    "Values: a date YYYY-MM-DD means that whole day, on a date or datetime column alike "
    "(= any time that day, > from the next day, <= through its end); a datetime YYYY-MM-DDTHH:MM "
    "compares at that instant. A relative day stands wherever a date does: today, today-30d, "
    "today+2w, today-3m, today-1y (d/w/m/y), worked out each time the filter is read, in the "
    "site's time zone. < today-30d = more than 30 days ago; >= today-7d = 7 days ago or later "
    "(8 days with today; period last_7 is 7). between(value, value2) includes both ends. A time "
    "of day column takes HH:MM; a between whose start is later than its end runs past midnight "
    '(22:00 to 06:00). isnull true = empty (NULL, and "" on a text column), false = has a '
    "value. period takes a key (mtd, pmtd, last_30...): describe_dataset lists them with "
    "their dates."
)

#: A ``filter_tree`` tool argument's description: the shape, the ops and the
#: value grammar. Every MCP tool that takes a tree uses it (a test walks
#: ``tools/list`` to hold that).
FILTER_TREE_TOOL_DOC = (
    'Nested AND/OR filter: {"and": [{"field": "status", "op": "=", "value": "open"}, {"or": [...]}, '
    '{"field": "created_at", "op": "<", "value": "today-30d"}, {"field": "created_at", "op": "period", '
    '"value": "mtd"}]}; {"not": node} negates. Ops: = != > >= < <= between(value,value2) in(list) contains '
    "isnull period; describe_dataset lists each field's ops. " + FILTER_GRAMMAR_DOC
)

#: Canonical operators. ``=`` / ``!=`` compare exactly; ``contains`` is a
#: case-insensitive substring; ``in`` takes a list; ``between`` takes ``value``
#: and ``value2``, both included; ``isnull`` takes a boolean (on a text column
#: an empty string counts as empty); ``period`` a relative-date key.
#:
#: **Dates.** A value without a time (``2026-01-31``, or a relative day such as
#: ``today-30d``, see :func:`relative_day`) means that whole day, on a date or
#: a datetime column alike: ``= 2026-01-05`` is any time that day, ``> `` it is
#: from the next day, ``between 2026-01-01 and 2026-01-31`` includes the 31st.
#: A value with a time compares at that instant.
OPS: tuple[str, ...] = ("=", "!=", ">", ">=", "<", "<=", "between", "in", "contains", "isnull", "period")

#: Word spellings a builder or an agent may emit — normalised before compiling.
ALIASES: dict[str, str] = {
    "eq": "=",
    "==": "=",
    "is": "=",
    "ne": "!=",
    "is not": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "after": ">=",
    "before": "<",
    "icontains": "contains",
    "relative": "period",
}

_CMP_LOOKUP = {">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}

_DATE_TYPES = frozenset({"date", "datetime"})
_NUMBER_TYPES = frozenset({"integer", "float", "decimal"})

#: A filter dropdown's "(empty)" choice as a flat value (``?note=__empty__``).
#: In a tree "has no value" is the ``isnull`` op, so this literal is refused
#: there rather than compared with (it would match nothing, a clean 0).
EMPTY_VALUE = "__empty__"

#: Guard rails: a stored tree is user/agent input.
MAX_DEPTH = 8
MAX_LEAVES = 100


class FilterTreeError(ValueError):
    """A filter tree can't be applied as written. ``problems`` lists every
    issue found (path-addressed, e.g. ``and[1].field: unknown field 'stauts'``)
    so a builder or an agent can fix them all in one round trip."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


def normalize_op(op: object) -> Optional[str]:
    """The canonical spelling of *op*, or None if it isn't an operator."""
    if not isinstance(op, str):
        return None
    op = op.strip()
    op = ALIASES.get(op.lower(), op)
    return op if op in OPS else None


def ops_for_type(col_type: str) -> list[str]:
    """The operators that make sense for a column type — what a builder offers."""
    if col_type in _DATE_TYPES:
        return ["=", "!=", ">", ">=", "<", "<=", "between", "period", "isnull"]
    if col_type in _NUMBER_TYPES:
        return ["=", "!=", ">", ">=", "<", "<=", "between", "in", "isnull"]
    if col_type == "time":
        # A time of day (09:30): compared like a number, no periods.
        return ["=", "!=", ">", ">=", "<", "<=", "between", "in", "isnull"]
    if col_type == "boolean":
        return ["=", "isnull"]
    if col_type == "fk":
        return ["=", "!=", "in", "isnull"]
    return ["=", "!=", "in", "contains", "isnull"]


#: A day relative to today: ``today``, ``today-30d``, ``today+2w``,
#: ``today-3m``, ``today-1y`` (days, weeks, months, years). A space where the
#: sign goes (``today 2w``) is a ``+`` a query string decoded: unencoded, ``+``
#: arrives as a space, so it's read as one.
_RELATIVE_DAY = re.compile(r"^\s*today\s*(?:(?:([+-])|\s)\s*(\d{1,12})\s*([dwmy]))?\s*$", re.IGNORECASE)
_UNIT_WORDS = {"d": "day", "w": "week", "m": "month", "y": "year"}


def is_relative_day(value: object) -> bool:
    """Whether *value* is a relative day (``today``, ``today-30d``…)."""
    return isinstance(value, str) and _RELATIVE_DAY.match(value) is not None


def relative_day(value: object, today: Optional[date] = None) -> Optional[date]:
    """The date a relative day stands for, worked out from *today* (default:
    today in the site's time zone) every time a filter is applied, so a stored "older than
    30 days" never goes stale. ``None`` when *value* isn't one. A month or
    year step keeps the day of the month where it can (Mar 31 - 1m is Feb 28)."""
    match = _RELATIVE_DAY.match(value) if isinstance(value, str) else None
    if match is None:
        return None
    if today is None:
        from .dateranges import site_today

        today = site_today()
    sign, count, unit = match.groups()
    if count is None:
        return today
    n = int(count) * (-1 if sign == "-" else 1)
    try:
        unit = unit.lower()
        if unit == "d":
            return today + timedelta(days=n)
        if unit == "w":
            return today + timedelta(weeks=n)
        months = n if unit == "m" else 12 * n
        index = today.year * 12 + today.month - 1 + months
        year, month = divmod(index, 12)
        import calendar

        return date(year, month + 1, min(today.day, calendar.monthrange(year, month + 1)[1]))
    except (OverflowError, ValueError):
        raise _Bad(f"{value!r} is outside the calendar") from None


def relative_day_label(value: str) -> str:
    """``today-30d`` → ``30 days ago``; ``today+1w`` → ``1 week from now``."""
    match = _RELATIVE_DAY.match(value)
    if match is None:
        return value
    sign, count, unit = match.groups()
    if count is None or int(count) == 0:
        return "today"
    word = _UNIT_WORDS[unit.lower()] + ("" if int(count) == 1 else "s")
    return f"{int(count)} {word} ago" if sign == "-" else f"{int(count)} {word} from now"


def _relative_comparison(op: str, value: str) -> Optional[str]:
    """A comparison with a relative day in words, so it can't be read
    backwards: ``< today-30d`` is "more than 30 days ago" (not "< 30 days
    ago", which reads as *less* than 30 days ago). None for other ops."""
    label = relative_day_label(value)
    past = label.endswith(" ago")
    if op == "<":
        return f"more than {label}" if past else f"before {label}"
    if op == ">":
        return f"less than {label}" if past else f"after {label}"
    if op == "<=":
        return f"{label} or earlier"
    if op == ">=":
        return f"{label} or later"
    return None


def is_empty(tree: object) -> bool:
    """True for "no filter": ``None`` or an empty dict."""
    return tree is None or tree == {}


# -- value coercion -----------------------------------------------------------


# A leaf without a value: what to send instead, in the API's and the builder's words.
_VALUE_REQUIRED = "a value is required (to match empty values use op 'isnull', \"is empty\" in the condition builder)"

class _Bad(Exception):
    """Internal: a value couldn't be coerced (message is the reason). ``key``
    is the leaf key the problem is in (``value``, or ``value2``)."""

    def __init__(self, message: str, key: str = "value") -> None:
        super().__init__(message)
        self.key = key


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _missing_value(op: str, value: Any, value2: Any) -> Optional[_Bad]:
    """The problem with a leaf that lacks what its operator needs, in that
    operator's words (None when nothing is missing). ``=``/``!=`` keep the
    "use isnull to match empty" hint; the rest say what they compare with."""
    if op == "between":
        if _blank(value):
            return _Bad("between needs a first value (value) and a second (value2), both included")
        if _blank(value2):
            return _Bad("between needs a second value: value2 (both ends are included)", key="value2")
        return None
    if op == "in":
        if not isinstance(value, list) or not value:
            return _Bad("'in' needs a non-empty list of values")
        if any(_blank(v) for v in value):
            return _Bad("'in' has a blank value in its list (to match empty values use op 'isnull')")
        return None
    if not _blank(value):
        return None
    if op in _CMP_LOOKUP:
        return _Bad(f"{op!r} needs a value to compare with")
    if op == "period":
        return _Bad("period needs a period key, such as mtd, last_30 or this_year")
    if op == "contains":
        return _Bad("contains needs the text to look for (to match empty values use op 'isnull')")
    return _Bad(_VALUE_REQUIRED)


def _coerce(value: Any, col_type: str) -> Any:
    """Coerce one leaf value to the column's Python type (raises ``_Bad``)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise _Bad(_VALUE_REQUIRED)
    if col_type in _DATE_TYPES:
        return _coerce_date(value, col_type)
    if col_type == "time":
        return _coerce_time(value)
    if col_type == "boolean":
        return _coerce_bool(value)
    if col_type in _NUMBER_TYPES:
        return _coerce_number(value, col_type)
    if col_type == "fk":
        if isinstance(value, bool):
            raise _Bad(f"expected a primary key, got {value!r}")
        if isinstance(value, int):
            return value
        text = str(value).strip()
        return int(text) if text.lstrip("-").isdigit() else text
    if isinstance(value, (dict, list)):
        raise _Bad(f"expected a single value, got {type(value).__name__}")
    return value if isinstance(value, (int, float, bool)) else str(value)


#: The one time-of-day grammar, on every road (a tree, a flat lookup, a bare
#: key): ``H:MM`` or ``HH:MM``, optionally ``:SS`` and a fraction. ``18`` or
#: ``0930`` (which ``time.fromisoformat`` takes) and ``9am`` are refused.
_TIME_OF_DAY = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?$")


def parse_time(value: Any) -> time:
    """A time of day from a ``time`` or ``H:MM[:SS]`` text; ValueError otherwise."""
    if isinstance(value, time):
        return value
    match = _TIME_OF_DAY.match(str(value).strip())
    if match is None:
        raise ValueError(f"not a time of day: {value!r}")
    hh, mm, ss, frac = match.groups()
    return time(int(hh), int(mm), int(ss or 0), int((frac or "0").ljust(6, "0")))


def _coerce_time(value: Any) -> time:
    """A time of day: a ``time`` or ``HH:MM`` / ``HH:MM:SS`` (raises ``_Bad``)."""
    try:
        return parse_time(value)
    except ValueError:
        raise _Bad(f"expected a time of day like 09:30, got {value!r}") from None


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "y", "on"):
        return True
    if text in ("false", "0", "no", "n", "off"):
        return False
    raise _Bad(f"expected true/false, got {value!r}")


def _coerce_number(value: Any, col_type: str) -> Any:
    if isinstance(value, bool):
        raise _Bad(f"expected a number, got {value!r}")
    if isinstance(value, int) or (isinstance(value, (float, Decimal)) and col_type != "integer"):
        return value
    text = str(value).strip()
    try:
        if col_type == "decimal":
            number: Any = Decimal(text)
            if not number.is_finite():
                raise InvalidOperation
            return number
        number = float(text) if any(c in text for c in ".eE") else int(text)
    except (ValueError, InvalidOperation):
        raise _Bad(f"expected a number, got {value!r}") from None
    if col_type == "integer" and isinstance(number, float):
        # The column would truncate it (= 1.5 meaning = 1), as a flat lookup refuses.
        if not number.is_integer():
            raise _Bad(f"expected a whole number, got {value!r}")
        number = int(number)
    return number


def _coerce_date(value: Any, col_type: str) -> Any:
    from django.conf import settings
    from django.utils import timezone

    if isinstance(value, datetime):
        parsed: date | datetime = value
    elif isinstance(value, date):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text) if ("T" in text or " " in text) else date.fromisoformat(text)
        except ValueError:
            raise _Bad(
                f"expected a date (2026-01-31, the whole day), a datetime (2026-01-31T14:00) or a "
                f"relative day (today, today-30d, today+2w, today-3m, today-1y), got {value!r}"
            ) from None
    if col_type == "date":
        return parsed.date() if isinstance(parsed, datetime) else parsed
    # datetime column: a bare date means local midnight.
    if not isinstance(parsed, datetime):
        parsed = datetime(parsed.year, parsed.month, parsed.day)
    if settings.USE_TZ and timezone.is_naive(parsed):
        from .dateranges import filter_timezone

        # The site's zone, whoever reads the filter (dateranges docstring). A
        # wall time that doesn't exist (the hour a DST change skips) takes the
        # offset before the change, so 02:30 reads as 03:30 after it; one that
        # happens twice is its first occurrence (fold=0).
        parsed = timezone.make_aware(parsed, filter_timezone())
    return parsed


def _period_bounds(key: str, col_type: str, today: Optional[date]) -> tuple[Any, Any]:
    from .dateranges import _local_midnight

    bounds = relative_dates(key, today)
    if bounds is None:  # pragma: no cover — guarded by is_period()
        raise _Bad(f"unknown period {key!r}")
    since, until = bounds
    if col_type == "date":
        return since, until
    return _local_midnight(since), _local_midnight(until)


# -- compile / validate -------------------------------------------------------


class _Compiler:
    def __init__(
        self,
        columns: dict[str, str],
        filterable: set[str],
        today: Optional[date],
        text_columns: Optional[set[str]] = None,
        coercers: Optional[dict[str, Callable[[Any], Any]]] = None,
    ) -> None:
        self.columns = columns
        self.filterable = filterable
        self.today = today
        self.text_columns = text_columns or set()
        self.coercers = coercers or {}
        self.problems: list[str] = []
        self.leaves = 0

    def node(self, node: Any, path: str, depth: int) -> Optional[Q]:
        where = path or "filter"
        if depth > MAX_DEPTH:
            self.problems.append(f"{where}: nested deeper than {MAX_DEPTH} levels")
            return None
        if not isinstance(node, dict):
            self.problems.append(f"{where}: expected an object, got {type(node).__name__}")
            return None
        branches = [k for k in ("and", "or", "not") if k in node]
        if len(branches) > 1:
            self.problems.append(f"{where}: a node is one of and/or/not or a leaf, not several")
            return None
        if branches:
            return self.branch(node, branches[0], path, depth)
        return self.leaf(node, where)

    def branch(self, node: dict, joiner: str, path: str, depth: int) -> Optional[Q]:
        prefix = f"{path}." if path else ""
        if joiner == "not":
            inner = self.node(node["not"], f"{prefix}not", depth + 1)
            return None if inner is None else ~inner
        children = node[joiner]
        if not isinstance(children, list) or not children:
            self.problems.append(f"{prefix}{joiner}: must be a non-empty list")
            return None
        parts = [self.node(child, f"{prefix}{joiner}[{i}]", depth + 1) for i, child in enumerate(children)]
        if any(p is None for p in parts):
            return None  # the child already recorded why
        result = parts[0]
        assert result is not None
        for part in parts[1:]:
            assert part is not None
            result = (result & part) if joiner == "and" else (result | part)
        return result

    def leaf(self, node: dict, where: str) -> Optional[Q]:
        self.leaves += 1
        if self.leaves == MAX_LEAVES + 1:
            self.problems.append(f"filter: more than {MAX_LEAVES} conditions")
        if self.leaves > MAX_LEAVES:
            return None
        unknown_keys = set(node) - {"field", "op", "value", "value2"}
        if unknown_keys:
            self.problems.append(f"{where}: unexpected key(s) {sorted(unknown_keys)}")
            return None
        field = node.get("field")
        if not isinstance(field, str) or not field:
            self.problems.append(f"{where}.field: a column name is required")
            return None
        if field not in self.columns:
            self.problems.append(f"{where}.field: unknown field {field!r}")
            return None
        if field not in self.filterable:
            self.problems.append(f"{where}.field: {field!r} is not filterable on this dataset")
            return None
        col_type = self.columns[field]
        op = normalize_op(node.get("op"))
        if op is None:
            self.problems.append(f"{where}.op: unknown operator {node.get('op')!r}; use one of {list(OPS)}")
            return None
        if op not in ops_for_type(col_type):
            self.problems.append(
                f"{where}.op: {op!r} does not apply to {field!r} ({col_type}); use one of {ops_for_type(col_type)}"
            )
            return None
        try:
            return self.condition(field, col_type, op, node.get("value"), node.get("value2"))
        except _Bad as exc:
            self.problems.append(f"{where}.{exc.key}: {exc}")
            return None

    def value(self, field: str, col_type: str, value: Any) -> Any:
        """*value* as the column holds it: the type's coercion, then the
        column's own (a model field's ``to_python``: a UUID, a duration, a
        related row's key), so a value the database would refuse is refused
        here, when the filter is saved, not when a page later runs it."""
        coerced = _coerce(value, col_type)
        coercer = self.coercers.get(field)
        if coercer is None:
            return coerced
        try:
            return coercer(coerced)
        except Exception as exc:  # noqa: BLE001 — ValidationError, ValueError, TypeError…
            detail = getattr(exc, "messages", None)
            reason = "; ".join(str(m) for m in detail) if detail else str(exc)
            raise _Bad(f"{value!r} isn't a value {field!r} can hold ({reason})") from None

    def condition(self, field: str, col_type: str, op: str, value: Any, value2: Any) -> Q:
        missing = None if op == "isnull" else _missing_value(op, value, value2)
        if missing is not None:
            raise missing
        if op != "isnull" and EMPTY_VALUE in (value if isinstance(value, list) else [value, value2]):
            raise _Bad(
                f"{EMPTY_VALUE!r} is a dropdown's (empty) choice, not a value; "
                "say 'has no value' with op 'isnull' (value false for 'has a value')"
            )
        if op == "isnull":
            flag = True if value is None else _coerce_bool(value)
            if field in self.text_columns:
                # A text field stores "no value" as "" far more often than NULL.
                empty = Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
                return empty if flag else ~empty
            return Q(**{f"{field}__isnull": flag})
        if col_type in _DATE_TYPES and op in ("=", "!=", ">", ">=", "<", "<=", "between"):
            return self.date_condition(field, col_type, op, value, value2)
        if op == "period":
            if not is_period(value):
                raise _Bad(f"unknown period {value!r}")
            since, until = _period_bounds(str(value), col_type, self.today)
            return Q(**{f"{field}__gte": since, f"{field}__lt": until})
        if op == "in":
            if not isinstance(value, list) or not value:
                raise _Bad("'in' takes a non-empty list")
            return Q(**{f"{field}__in": [self.value(field, col_type, v) for v in value]})
        if op == "contains":
            return Q(**{f"{field}__icontains": str(_coerce(value, col_type))})
        if op == "between":
            lo, hi = self.value(field, col_type, value), self.value(field, col_type, value2)
            if col_type == "time" and lo > hi:
                # An overnight window (22:00 to 02:00) wraps midnight.
                return Q(**{f"{field}__gte": lo}) | Q(**{f"{field}__lte": hi})
            if lo > hi:
                raise _Bad(_reversed(value, value2))
            return Q(**{f"{field}__gte": lo, f"{field}__lte": hi})
        coerced = self.value(field, col_type, value)
        if op == "=":
            return Q(**{field: coerced})
        if op == "!=":
            return ~Q(**{field: coerced})
        return Q(**{f"{field}__{_CMP_LOOKUP[op]}": coerced})

    def date_condition(self, field: str, col_type: str, op: str, value: Any, value2: Any) -> Q:
        """A comparison on a date or datetime column, where a value without a
        time means its whole day (see ``OPS``)."""
        start, end = self.bounds(value, col_type)
        if op == "between":
            _, high = self.bounds(value2, col_type)
            # Reversed ends are refused when they're always reversed: two fixed
            # dates, or two relative days. A fixed date and a relative one can
            # pass each other as the days go by, and are then simply empty.
            # Judged on the values as written, before the calendar-edge clamp,
            # so the answer doesn't depend on the site's zone.
            if is_relative_day(value) == is_relative_day(value2):
                written_start, _ = self.bounds(value, col_type, clamp=False)
                _, written_high = self.bounds(value2, col_type, clamp=False)
                if written_high.below(written_start):
                    raise _Bad(_reversed(value, value2))
            return _cmp(field, "gte", start) & high.upper(field)
        if op in ("=", "!="):
            same = _cmp(field, "gte", start) & end.upper(field) if end.is_day else _cmp(field, "exact", start)
            return same if op == "=" else ~same
        if op == ">=":
            return _cmp(field, "gte", start)
        if op == "<":
            return _cmp(field, "lt", start)
        if op == ">":
            # After a day on a datetime column: from the next midnight.
            return _cmp(field, "gte", end.value) if not end.inclusive else _cmp(field, "gt", start)
        return end.upper(field)  # "<="

    def bounds(self, value: Any, col_type: str, *, clamp: bool = True) -> tuple[Any, _Upper]:
        """Where *value* starts, and how to say "up to and including it". A day
        on a date column is itself (``<=``); on a datetime column it runs to the
        next local midnight (``<``); an instant is itself (``<=``). ``clamp``
        (the default) turns an instant past a calendar edge into the edge, as
        the database needs; without it, the values as written."""
        keep: Callable[[Any], Any] = _clamp if clamp else (lambda v: v)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise _Bad(_VALUE_REQUIRED)
        day = relative_day(value, self.today)
        if day is None and isinstance(value, date) and not isinstance(value, datetime):
            day = value
        if day is None and isinstance(value, str) and len(value.strip()) == 10:
            try:
                day = date.fromisoformat(value.strip())
            except ValueError:
                day = None
        if col_type == "date":
            if day is None:
                day = _coerce_date(value, "date")
            return day, _Upper(day, inclusive=True, is_day=True)
        if day is not None:
            from .dateranges import _local_midnight

            # The calendar's last day has no next midnight: it runs to the end.
            following: Any = _EDGE_MAX if day >= date.max else keep(_local_midnight(day + timedelta(days=1)))
            return keep(_local_midnight(day)), _Upper(following, inclusive=False, is_day=True)
        instant = keep(_coerce_date(value, col_type))
        return instant, _Upper(instant, inclusive=True, is_day=False)


class _Upper:
    """The top of a date comparison: a value and whether it's included."""

    def __init__(self, value: Any, *, inclusive: bool, is_day: bool) -> None:
        self.value = value
        self.inclusive = inclusive
        self.is_day = is_day

    def upper(self, field: str) -> Q:
        return _cmp(field, "lte" if self.inclusive else "lt", self.value)

    def below(self, start: Any) -> bool:
        """Whether this top lies under *start*, so nothing is between them."""
        try:
            return bool(start > self.value if self.inclusive else start >= self.value)
        except (TypeError, OverflowError):  # a date against a datetime; zones past an edge
            return False


class _Edge:
    """An end of the calendar a stored instant can't reach: a datetime whose
    UTC form falls outside year 1..9999 (9999-12-31T23:59 in a zone west of
    UTC, 0001-01-01 east of it). Compared with it, every value is before
    ``_EDGE_MAX`` and after ``_EDGE_MIN``, so a filter on it is clamped to
    "every row with a value" or "none", never an overflow in the database."""

    def __init__(self, rank: int) -> None:
        self.rank = rank

    def __lt__(self, other: Any) -> bool:
        return self.rank < (other.rank if isinstance(other, _Edge) else 0)

    def __gt__(self, other: Any) -> bool:
        return self.rank > (other.rank if isinstance(other, _Edge) else 0)

    def __le__(self, other: Any) -> bool:
        return not self > other

    def __ge__(self, other: Any) -> bool:
        return not self < other

    def __repr__(self) -> str:
        return "the end of the calendar" if self.rank > 0 else "the start of the calendar"


_EDGE_MIN = _Edge(-1)
_EDGE_MAX = _Edge(1)


def _clamp(value: Any) -> Any:
    """*value*, or the calendar edge it lies past once stored (as UTC)."""
    if isinstance(value, _Edge) or not isinstance(value, datetime) or value.tzinfo is None:
        return value
    from datetime import timezone as dt_timezone

    try:
        value.astimezone(dt_timezone.utc)
    except OverflowError:
        return _EDGE_MAX if value.year > 5000 else _EDGE_MIN
    return value


def _cmp(field: str, lookup: str, value: Any) -> Q:
    """``field <lookup> value``, with a calendar edge read as ±infinity."""
    if isinstance(value, _Edge):
        upward = lookup in ("gt", "gte")
        everything = (value.rank < 0) == upward if lookup != "exact" else False
        return Q(**{f"{field}__isnull": False}) if everything else Q(**{f"{field}__in": []})
    if lookup == "exact":
        return Q(**{field: value})
    return Q(**{f"{field}__{lookup}": value})


def _reversed(value: Any, value2: Any) -> str:
    return f"between {value!r} and {value2!r} holds nothing: the first end is after the second; swap them"


def compile_filter_tree(
    tree: Any,
    *,
    columns: dict[str, str],
    filterable: set[str],
    today: Optional[date] = None,
    text_columns: Optional[set[str]] = None,
    coercers: Optional[dict[str, Callable[[Any], Any]]] = None,
) -> Optional[Q]:
    """Compile *tree* to a ``Q`` (``None`` for an empty tree).

    ``columns`` maps column name → schema type (``Dataset.columns()``);
    ``filterable`` is the set of names the dataset allows filtering on.
    Raises :class:`FilterTreeError` listing every problem — never drops a
    condition. ``today`` pins the date ``period`` leaves and relative days
    (``today-30d``) resolve against (default: the local date).
    ``text_columns`` names the string columns that really hold text, where
    ``isnull`` also matches ``""``; a "string" that is a UUID or JSON field
    can't be compared with ``""``, so it's left out.
    ``coercers`` maps a column to a callable that turns a coerced value into
    what the column holds, raising on one it can't (a model field's
    ``to_python``): the proof, at save time, that a UUID, a duration or a
    related row's key will run.
    """
    if is_empty(tree):
        return None
    compiler = _Compiler(columns, filterable, today, text_columns, coercers)
    q = compiler.node(tree, "", 0)
    if compiler.problems:
        raise FilterTreeError(compiler.problems)
    return q


def validate_filter_tree(
    tree: Any,
    *,
    columns: dict[str, str],
    filterable: set[str],
    coercers: Optional[dict[str, Callable[[Any], Any]]] = None,
) -> list[str]:
    """Every problem with *tree* as a list of messages (empty = valid)."""
    try:
        compile_filter_tree(tree, columns=columns, filterable=filterable, coercers=coercers)
    except FilterTreeError as exc:
        return exc.problems
    return []


def and_trees(*trees: Any) -> Any:
    """AND several trees together, skipping empty ones. Returns ``{}`` when all
    are empty, the tree itself when only one isn't."""
    parts: list[Any] = []
    for t in trees:
        if is_empty(t):
            continue
        # Splice a top-level AND in rather than nesting it — same meaning, and
        # the one-line reading stays flat ("A AND B AND C", not "(A AND B) AND C").
        if isinstance(t, dict) and set(t) == {"and"} and isinstance(t["and"], list) and t["and"]:
            parts.extend(t["and"])
        else:
            parts.append(t)
    if not parts:
        return {}
    if len(parts) == 1:
        return parts[0]
    return {"and": parts}


def tree_fields(tree: Any) -> set[str]:
    """Every column name a tree's leaves reference (well-formed parts only)."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for joiner in ("and", "or"):
            if isinstance(node.get(joiner), list):
                for child in node[joiner]:
                    walk(child)
                return
        if "not" in node:
            walk(node["not"])
            return
        if isinstance(node.get("field"), str):
            found.add(node["field"])

    walk(tree)
    return found


# -- the one-line readable form -----------------------------------------------

_OP_WORDS = {
    "=": "=",
    "!=": "≠",
    ">": ">",
    ">=": "≥",
    "<": "<",
    "<=": "≤",
    "contains": "contains",
}


def _fmt_value(value: Any, choices: Optional[dict[str, str]] = None) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if choices and str(value) in choices:
        label = choices[str(value)]
        return f"“{label}”" if " " in label else label
    if is_relative_day(value):
        return relative_day_label(str(value))
    if isinstance(value, str):
        when = _fmt_iso_datetime(value)
        if when is not None:
            return when
        return f"“{value}”" if " " in value else value
    return str(value)


def _fmt_iso_datetime(text: str) -> Optional[str]:
    """An ISO datetime as people read it, in the site's time zone:
    ``2026-10-19 14:05``, and ``2026-10-19 00:00`` at midnight. The time is
    always kept, because a date alone means the whole day (``OPS``): ``>
    2026-10-19`` and ``> 2026-10-19T00:00`` are different filters and must
    read differently. None for anything that isn't a datetime."""
    text = text.strip()
    if len(text) < 16 or text[4:5] != "-" or text[10:11] not in ("T", " "):
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        from django.utils import timezone

        from .dateranges import filter_timezone

        parsed = timezone.localtime(parsed, filter_timezone())
    if parsed.second or parsed.microsecond:
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    return parsed.strftime("%Y-%m-%d %H:%M")


def describe_filter_tree(
    tree: Any,
    labels: Optional[dict[str, str]] = None,
    value_labels: Optional[dict[str, dict[str, str]]] = None,
) -> str:
    """A one-line human reading of *tree*, e.g.
    ``Status = open AND (Priority in High, Urgent OR Age > 30) AND Created: Month to date``.

    Display only, but **faithful**: two trees that read the same compile to
    the same condition. So a value with a time keeps it (``2026-01-31 00:00``
    is not the day ``2026-01-31``), and a comparison with a relative day is
    put in words that can't be read backwards (``< today-30d`` is "more than
    30 days ago"). ``labels`` maps column names to display labels (falls back
    to the name); ``value_labels`` maps a column to ``{stored value: label}``
    for its choices (``Dataset.value_labels()``). Malformed parts render as
    ``?`` rather than raising, so a broken stored filter can still be shown.
    """
    labels = labels or {}
    value_labels = value_labels or {}
    if is_empty(tree):
        return "All rows"

    def render(node: Any, top: bool) -> str:
        if not isinstance(node, dict):
            return "?"
        for joiner in ("and", "or"):
            children = node.get(joiner)
            if isinstance(children, list):
                inner = f" {joiner.upper()} ".join(render(c, False) for c in children) or "?"
                return inner if top or len(children) < 2 else f"({inner})"
        if "not" in node:
            return f"NOT {render(node['not'], False)}"
        if not isinstance(node.get("field"), str) or set(node) - {"field", "op", "value", "value2"}:
            # Not a condition at all: show what's stored rather than "? ? None".
            import json

            text = json.dumps(node, default=str, ensure_ascii=False)
            return f"(not a condition: {text[:80]}{'…' if len(text) > 80 else ''})"
        field = node.get("field")
        name = labels.get(field, field) if isinstance(field, str) else "?"
        choices = value_labels.get(field) if isinstance(field, str) else None
        op = normalize_op(node.get("op"))
        value = node.get("value")
        if op == "period":
            return f"{name}: {period_label(str(value))}"
        if op == "isnull":
            empty = True if value is None else str(value).lower() not in ("false", "0", "no")
            return f"{name} is {'empty' if empty else 'not empty'}"
        if op == "in":
            items = value if isinstance(value, list) else [value]
            return f"{name} in {', '.join(_fmt_value(v, choices) for v in items)}"
        if op == "between":
            return f"{name} between {_fmt_value(value, choices)} and {_fmt_value(node.get('value2'), choices)}"
        if op is None:
            raw = node.get("op")
            said = "no operator" if raw in (None, "") else f"operator {raw!r} isn't one"
            return f"{name} ({said})" + ("" if value is None else f" {_fmt_value(value, choices)}")
        if is_relative_day(value):
            words = _relative_comparison(op, str(value))
            if words is not None:
                return f"{name} {words}"
        return f"{name} {_OP_WORDS.get(op, op)} {_fmt_value(value, choices)}"

    return render(tree, True)
