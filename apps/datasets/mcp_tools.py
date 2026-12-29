"""Register dataset MCP tools.

Exposes each ``enable_mcp`` dataset as a ``query_dataset_<key>`` tool (rows, or
a grouped series when ``group_by`` is passed), plus a site-level
``list_datasets`` tool. Mirrors ``apps/search/mcp_tools.py``: a full run
registers everything present and subscribes an ``add_register_hook`` so datasets
declared after this app's ready() self-expose (INSTALLED_APPS-order independent).

Guarded so that if ``apps.mcp`` isn't installed (or MCP is off site-wide) this
is a silent no-op — the REST + in-process surfaces still work.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Callable, Literal, NotRequired, TypedDict, cast

from django.http import HttpRequest, QueryDict

from apps.mcp.server import ToolError, tool_error

from .filter_tree import FILTER_TREE_TOOL_DOC
from .registry import DatasetDef, all_defs

logger = logging.getLogger(__name__)


# Result shapes. Each tool's outputSchema is derived from its success type
# (``apps.mcp.typed_output``). The envelope is typed; rows, series points,
# cells and the scalar value are whatever each registered dataset's columns
# hold (downstream code), so those stay open. A refusal is a ``ToolError``,
# sent as text only.


class RowsResult(TypedDict):
    """Rows mode (no group_by, no scalar)."""

    key: str
    mode: Literal["rows"]
    count: int
    results: Annotated[list[dict[str, Any]], "One object per row, keyed by column; 'url' when the row has a page."]


class SeriesResult(TypedDict):
    """Series mode (group_by): [{label, value}], plus key/lo/hi for buckets."""

    key: str
    mode: Literal["series"]
    count: int
    series: list[dict[str, Any]]


class CellsResult(TypedDict):
    """Cells mode (group_by + group_by2): the complete grid."""

    key: str
    mode: Literal["cells"]
    count: int
    cells: Annotated[list[dict[str, Any]], "[{x, x_label, y, y_label, value}], row-major by y then x."]


class ScalarResult(TypedDict):
    """Scalar mode: one aggregate."""

    key: str
    mode: Literal["scalar"]
    agg: str
    measure: str | None
    value: Annotated[Any, "The aggregate; None when there is nothing to aggregate."]


QueryResult = RowsResult | SeriesResult | CellsResult | ScalarResult


class DatasetListItem(TypedDict):
    key: str
    label: str
    description: str
    query_tool: Annotated[str | None, "This dataset's query_dataset_<key> tool, or None when it has none."]


class DatasetList(TypedDict):
    results: list[DatasetListItem]


class ColumnInfo(TypedDict):
    name: str
    label: str
    type: str
    role: Annotated[str, "dimension or measure."]
    unit: str | None
    computed: NotRequired[Annotated[bool, "A declared ratio measure, not a stored column."]]


class DatasetDescription(TypedDict):
    """``Dataset.schema()``: the columns, filter widgets and capabilities."""

    key: str
    label: str
    description: str
    columns: list[ColumnInfo]
    filters: Annotated[list[dict[str, Any]], "One widget per filterable field: name, type, ops, lookups, …"]
    aggs: list[str]
    links: Annotated[bool, "Rows carry a 'url' key."]
    value_grammar: str
    time_zone: str
    capabilities: list[str]


_RESERVED = {
    "ordering",
    "limit",
    "offset",
    "group_by",
    "group_by2",
    "sort",
    "scalar",
    "measure",
    "agg",
    "buckets",
    "auto",
    "auto_limit",
    "label_field",
    "bucket",
    "filter_tree",
}


def _tool_name(key: str) -> str:
    return f"query_dataset_{key}"


def _bucket_dimension(field: str, args: dict) -> dict | None:
    """Build a bucketed-dimension dict from tool args, or None for raw grouping.

    ``buckets`` (a JSON array of bucket objects) or ``auto`` (bool, with optional
    ``auto_limit``/``label_field``) turn ``field`` into a bucketed dimension.
    """
    if not field:
        return None
    raw_buckets = args.get("buckets")
    auto = bool(args.get("auto"))
    if not raw_buckets and not auto:
        return None
    dim: dict = {"field": field}
    if raw_buckets:
        dim["buckets"] = raw_buckets  # MCP args are JSON — already a list of dicts
    elif auto:
        opts: dict = {}
        if args.get("auto_limit"):
            opts["limit"] = args["auto_limit"]
        if args.get("label_field"):
            opts["label_field"] = args["label_field"]
        dim["auto"] = opts or True
    return dim


#: Tool-argument help for each explicit lookup suffix (``core._LOOKUPS_BY_TYPE``),
#: by the column's type: a date, a time of day and a number take different values.
_DATE_VALUE = "a date YYYY-MM-DD (the whole day), a datetime YYYY-MM-DDTHH:MM, or a relative day like today-30d"
_LOOKUP_HELP_DATE = {
    "gte": "{name} on or after this (" + _DATE_VALUE + "): >= today-7d is 7 days ago or later.",
    "gt": "{name} after this (" + _DATE_VALUE + "); after a day means from the next day.",
    "lte": "{name} on or before this (" + _DATE_VALUE + "); a day runs through its end.",
    "lt": "{name} before this (" + _DATE_VALUE + "): < today-30d is more than 30 days ago.",
    "period": "{name} within a relative period: today, yesterday, wtd, mtd, pmtd, qtd, ytd, last_<N> "
    "(N days ending today), … (describe_dataset lists them with their dates).",
}
_LOOKUP_HELP_TIME = {
    "gte": "{name} at or after this time of day, HH:MM (09:30).",
    "gt": "{name} after this time of day, HH:MM.",
    "lte": "{name} at or before this time of day, HH:MM.",
    "lt": "{name} before this time of day, HH:MM.",
}
_LOOKUP_HELP = {
    "gte": "{name} at or above this number.",
    "gt": "{name} above this number.",
    "lte": "{name} at or below this number.",
    "lt": "{name} below this number.",
    "ne": "{name} is not this value (rows without one are kept).",
    "icontains": "{name} contains this text (case-insensitive).",
}


def _lookup_help(col_type: str, lookup: str, name: str) -> str:
    """The description of ``<name>__<lookup>`` for a column of *col_type*."""
    table = _LOOKUP_HELP_DATE if col_type in ("date", "datetime") else _LOOKUP_HELP_TIME if col_type == "time" else {}
    text = table.get(lookup) or _LOOKUP_HELP[lookup]
    return text.format(name=name)


_EMPTY_HELP = " __empty__ matches rows with no value (NULL, or '' on text), as op isnull does in a filter_tree."


def _bare_help(col_type: str, name: str) -> str:
    """The description of the bare ``<name>`` filter arg for a column of *col_type*
    (what ``Dataset.flat_leaf`` takes)."""
    if col_type in ("date", "datetime"):
        text = (
            f"Filter by {name}: a day (2026-01-31, all of it), a datetime (2026-01-31T14:00), a relative day "
            "(today, today-3d, today+2w), a period key (mtd, last_30, … see describe_dataset) or "
            "today/yesterday/week/month/year. "
            f"Ranges: {name}__gte / {name}__lte / {name}__period."
        )
    elif col_type == "time":
        text = f"Filter by {name}: exactly this time of day, H:MM or HH:MM[:SS]. Ranges: {name}__gte / {name}__lt."
    elif col_type == "boolean":
        text = f"Filter by {name}: true or false."
    elif col_type in ("integer", "float", "decimal"):
        text = f"Filter by {name}: exactly this number. Ranges: {name}__gte / {name}__lt."
    elif col_type == "fk":
        text = f"Filter by {name}: the related row's id."
    else:
        text = f"Filter by {name} (exact value)."
    return text + _EMPTY_HELP


def _input_schema(dfn: DatasetDef) -> dict[str, Any]:
    """JSON Schema for a dataset tool. Filter field names are derived DB-free."""
    from .core import _AGG_NAMES, Dataset

    props: dict[str, Any] = {}
    declared_measures: list[str] = []
    try:
        ds = Dataset(dfn)
        types = ds.filter_column_types()
        for fname in ds.filter_field_names():
            props[fname] = {"type": "string", "description": _bare_help(types.get(fname, ""), fname)}
        # The explicit lookups each column's type takes, alongside its bare key.
        for fname in ds.filter_field_names():
            for lookup in ds.column_lookups(fname):
                props[f"{fname}__{lookup}"] = {
                    "type": "string",
                    "description": _lookup_help(types.get(fname, ""), lookup, fname),
                }
        declared_measures = list(ds.declared_measures())
    except Exception:
        # A dataset whose queryset can't be constructed at startup still gets a
        # usable (filter-less) tool rather than none.
        logger.exception("dataset %s: could not derive filter fields", dfn.key)

    props["filter_tree"] = {
        "type": "object",
        "description": "AND-ed with the flat filter args. " + FILTER_TREE_TOOL_DOC,
    }
    props["group_by"] = {
        "type": "string",
        "description": "Return a grouped series ([{label, value}]) by this dimension instead of rows.",
    }
    props["group_by2"] = {
        "type": "string",
        "description": (
            "With group_by, a second dimension: return a complete grid "
            "[{x, x_label, y, y_label, value}] (a heatmap) instead of a series. "
            "Each axis takes at most 30 distinct values."
        ),
    }
    props["sort"] = {
        "type": "string",
        "enum": ["category", "-category", "label", "-label", "value", "-value"],
        "description": (
            "Series order (default category: the dimension's order; label is the same order, by "
            "the stored value, not the label's text). value/-value ranks by the aggregate before "
            "limit applies, so -value with limit N is a top N."
        ),
    }
    props["buckets"] = {
        "type": "array",
        "description": (
            "With group_by, bucket the field (count-only) instead of grouping raw "
            "values. Each item: {key, label} plus one of {lo, hi} (numeric [lo,hi), "
            "hi omitted = open-ended), {value} (equals), {values:[…]} (in-group), or "
            "{other: true} (the complement of the listed values)."
        ),
        "items": {"type": "object"},
    }
    props["auto"] = {
        "type": "boolean",
        "description": "With group_by, auto-derive top-N value buckets (+ 'other') from the data.",
    }
    props["auto_limit"] = {
        "type": "integer",
        "minimum": 1,
        "description": "Max auto buckets before the rest fold into 'other' (default 12).",
    }
    props["label_field"] = {
        "type": "string",
        "description": "Column to label auto buckets by (else the value itself).",
    }
    props["bucket"] = {
        "type": "string",
        "description": "Rows mode: drill into one bucket's rows (its key from a bucketed series).",
    }
    props["scalar"] = {
        "type": "boolean",
        "description": (
            "Return a single KPI number (one ungrouped aggregate, no group_by) "
            "using measure + agg. Ignored when group_by is set."
        ),
    }
    measure_desc = "Numeric column to aggregate for a series/scalar (omit to count rows)."
    if declared_measures:
        measure_desc += (
            " Declared ratio measures (computed sum/sum, agg ignored): " + ", ".join(declared_measures) + "."
        )
    props["measure"] = {"type": "string", "description": measure_desc}
    props["agg"] = {
        "type": "string",
        "enum": list(_AGG_NAMES),
        "description": "Aggregation for the series/scalar (default count).",
    }
    props["ordering"] = {
        "type": "string",
        "description": "Comma-separated field names; prefix with '-' for descending.",
    }
    props["limit"] = {
        "type": "integer",
        "minimum": 1,
        "maximum": 500,
        "default": 50,
        "description": "Max rows/series points to return.",
    }
    props["offset"] = {
        "type": "integer",
        "minimum": 0,
        "default": 0,
        "description": "Row offset for paging (rows mode only).",
    }
    return {"type": "object", "properties": props, "additionalProperties": False}


def _build_query_tool(tool: Any, dfn: DatasetDef) -> None:
    def handler(args: dict[str, Any], *, _key: str = dfn.key) -> QueryResult | ToolError:
        from apps.mcp.server import current_context

        from .core import get_dataset
        from .registry import get_def, user_may_view_model

        ds = get_dataset(_key)
        dfn_now = get_def(_key)
        ctx = current_context()
        if ds is None or dfn_now is None or not user_may_view_model(dfn_now, getattr(ctx, "user", None)):
            return tool_error("not_found", f"dataset '{_key}' not found")

        request = _fake_context_request(getattr(ctx, "user", None))

        # Non-reserved args are filters — applied identically across rows,
        # series and scalar so the same filter contract holds in every mode.
        filters = {k: v for k, v in args.items() if k not in _RESERVED and v not in (None, "")}
        # The input schema refuses an unknown argument; a value a choices
        # column can never hold is refused here (it would read as a clean 0).
        problems = ds.unknown_filter_problems(filters)
        if problems:
            return tool_error("invalid_argument", "; ".join(problems))

        filter_tree = args.get("filter_tree") or None
        group_by = (args.get("group_by") or "").strip()
        # A bucketed dimension: group_by is the field, buckets/auto define the
        # bands → count-only [{key, label, value, lo, hi}].
        dimension = _bucket_dimension(group_by, args)
        group_by2 = (args.get("group_by2") or "").strip()
        if group_by and group_by2:
            try:
                cells = ds.cells(
                    group_by,
                    group_by2,
                    measure=(args.get("measure") or None),
                    agg=(args.get("agg") or "count"),
                    filters=filters,
                    request=request,
                    filter_tree=filter_tree,
                )
            except ValueError as exc:
                return tool_error("invalid_argument", str(exc))
            return {"key": _key, "mode": "cells", "count": len(cells), "cells": cells}
        if group_by:
            raw_sort = (args.get("sort") or "").strip()
            sort = (
                {"by": raw_sort.lstrip("-"), "dir": "desc" if raw_sort.startswith("-") else "asc"} if raw_sort else None
            )
            try:
                series = ds.series(
                    dimension if dimension is not None else group_by,
                    measure=(args.get("measure") or None),
                    agg=(args.get("agg") or "count"),
                    sort=sort,
                    limit=args.get("limit") or 50,
                    filters=filters,
                    request=request,
                    filter_tree=filter_tree,
                )
            except ValueError as exc:
                return tool_error("invalid_argument", str(exc))
            return {"key": _key, "mode": "series", "count": len(series), "series": series}

        if args.get("scalar"):
            try:
                value = ds.scalar(
                    measure=(args.get("measure") or None),
                    agg=(args.get("agg") or "count"),
                    filters=filters,
                    request=request,
                    filter_tree=filter_tree,
                )
            except ValueError as exc:
                return tool_error("invalid_argument", str(exc))
            return {
                "key": _key,
                "mode": "scalar",
                "agg": args.get("agg") or "count",
                "measure": args.get("measure") or None,
                "value": value,
            }

        # Expand every FK column so an agent sees names, not opaque pks.
        # ``bucket`` (+ the group_by/buckets/auto that define the dimension)
        # narrows to one bucket's rows — the drilldown behind a chart segment.
        bucket = (args.get("bucket") or "").strip() or None
        try:
            rows = ds.rows(
                filters=filters,
                ordering=(args.get("ordering") or ""),
                limit=args.get("limit") or 50,
                offset=args.get("offset") or 0,
                expand=sorted(ds.fk_column_names()),
                dimension=dimension if bucket else None,
                bucket=bucket,
                request=request,
                filter_tree=filter_tree,
            )
        except ValueError as exc:
            return tool_error("invalid_argument", str(exc))
        return {"key": _key, "mode": "rows", "count": len(rows), "results": rows}

    desc = (
        f"Query the '{dfn.label}' dataset. {dfn.description} "
        "Returns typed rows, or a grouped [{label, value}] series when group_by is set. "
        "Apply the filter args to reduce the rows. "
        "A row's 'url' (when present) is the page where that record can be viewed."
    ).strip()
    def unknown_hint(unknown: list[str], *, _key: str = dfn.key) -> str:
        """The primary-key advice Python and REST give, for an id/pk argument."""
        from .core import get_dataset

        ds = get_dataset(_key)
        if ds is None:
            return ""
        pk_keys = [k for k in unknown if ds._is_pk_key(k)]
        return ds._not_a_filter(pk_keys[0], ds.filter_column_types(), None) if pk_keys else ""

    tool(
        _tool_name(dfn.key),
        desc,
        _input_schema(dfn),
        requires_access=dfn.mcp_access,
        limited_gate=_limited_gate(dfn.key),
        unknown_argument_hint=unknown_hint,
        exists_for=_exists_for(dfn.key),
    )(handler)


def _exists_for(key: str) -> Callable[[Any], bool]:
    """A scoped dataset's tool exists only for people who may see its scope:
    its name, label and columns would otherwise tell anyone what another scope
    has (T2-1). Asked live, so a scope (or the policy) changing applies at once."""

    def exists(user: Any) -> bool:
        from apps.smallstack.scopes import may_see_scope

        from .registry import get_def

        dfn = get_def(key)
        return dfn is None or may_see_scope(user, dfn.scope)

    return exists


def _limited_gate(key: str) -> Callable[[Any], bool]:
    """What a group-limited token needs for this dataset's tool: the ``view``
    permission on its model, as every other reader of the dataset asks it."""

    def gate(user: Any) -> bool:
        from .registry import get_def, user_may_view_model

        dfn = get_def(key)
        return dfn is not None and user_may_view_model(dfn, user)

    return gate


def _fake_context_request(user: Any) -> HttpRequest:
    req = HttpRequest()
    req.method = "GET"
    req.user = user
    req.GET = QueryDict("", mutable=False)
    req.META = {}
    return req


def _late_hook(dfn: DatasetDef) -> None:
    if getattr(dfn, "enable_mcp", False):
        register_dataset_tools(only_def=dfn)


def register_dataset_tools(only_def: DatasetDef | None = None) -> int:
    """Register dataset MCP tools. Called from DatasetsConfig.ready().

    With ``only_def`` set, registers just that dataset's tool (the late hook).
    Returns the number of tools registered.
    """
    try:
        from apps.mcp.server import tool
    except Exception:
        logger.info("apps.mcp not available — skipping dataset MCP tools")
        return 0

    from .registry import may_view_any

    count = 0
    defs = [only_def] if only_def is not None else list(all_defs(dynamic=False))
    for dfn in defs:
        if not getattr(dfn, "enable_mcp", False):
            continue
        try:
            _build_query_tool(tool, dfn)
            count += 1
        except Exception:
            logger.exception("Failed to register MCP tool for dataset %s", dfn.key)

    # Per-dataset work done; the late hook stops here (list_datasets is
    # site-level and registered once on the full run).
    if only_def is not None:
        return count

    from .registry import add_register_hook

    add_register_hook(_late_hook)

    try:
        tool(
            "list_datasets",
            (
                "List the datasets you may read on this site — each is a named, filterable "
                "table of rows and columns, and what a metric is built on. Returns {key, label, "
                "description, query_tool}. Use a key with describe_dataset and metric_preview; "
                "query_tool names its query_dataset_<key> tool for pulling rows, or is null when "
                "this site doesn't publish one (metrics still work)."
            ),
            {"type": "object", "properties": {}, "additionalProperties": False},
            limited_gate=may_view_any,
            requires_access="readonly",
        )(_list_datasets_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register list_datasets MCP tool")

    try:
        tool(
            "describe_dataset",
            (
                "Describe one dataset before querying it or building a metric on it: typed "
                "columns (dimension vs measure), every filterable field with the filter_tree "
                "ops it accepts (and the relative period keys for date fields, each with "
                "what it covers and its dates now), the aggregations, its capabilities, and "
                "value_grammar: how to write a filter value (whole days, today-30d, HH:MM). "
                "Input: {key}."
            ),
            {
                "type": "object",
                "properties": {"key": {"type": "string", "description": "A dataset key from list_datasets."}},
                "required": ["key"],
                "additionalProperties": False,
            },
            limited_gate=may_view_any,
            requires_access="readonly",
        )(_describe_dataset_handler)
        count += 1
    except Exception:
        logger.exception("Failed to register describe_dataset MCP tool")

    return count


def caller_may_use(dfn: DatasetDef) -> bool:
    """Whether the current MCP caller clears *dfn*'s ``mcp_access`` tier — the
    same gate its ``query_dataset_<key>`` tool enforces. Site-level tools that
    take a dataset key (describe_dataset, the dashboards metric tools) call
    this so a key can't reach a dataset its own tool would refuse."""
    from apps.mcp.auth import check_tool_access
    from apps.mcp.server import ToolDef, current_context

    from .registry import user_may_view_model

    ctx = current_context()
    token = getattr(ctx, "token", None)
    user = getattr(ctx, "user", None)
    if not user_may_view_model(dfn, user):
        return False
    if token is not None:
        probe = ToolDef(
            name=_tool_name(dfn.key),
            description="",
            input_schema={},
            requires_access=dfn.mcp_access,
            limited_gate=_limited_gate(dfn.key),
        )
        return check_tool_access(token, probe) is None
    # In-process (no token): fall back to the user's live flags.
    if dfn.mcp_access == "staff":
        return bool(getattr(user, "is_staff", False))
    return bool(getattr(user, "is_authenticated", False))


def _describe_dataset_handler(args: dict[str, Any]) -> DatasetDescription | ToolError:
    from .core import get_dataset
    from .registry import get_def

    key = str(args.get("key") or "")
    dfn = get_def(key)
    ds = get_dataset(key) if dfn is not None and _caller_may_read(dfn) else None
    if ds is None:
        return tool_error("not_found", f"unknown dataset {key!r} — use list_datasets")
    from apps.mcp.server import current_context

    # The caller's view of the rows bounds what a dropdown's choices list.
    # schema() stays a plain dict (its other callers pass it on as one); the
    # cast is what this tool promises of it, and the test settings check it.
    return cast(DatasetDescription, ds.schema(_fake_context_request(getattr(current_context(), "user", None))))


def _list_datasets_handler(args: dict[str, Any]) -> DatasetList:
    """Every dataset the caller may read — the rule ``metric_preview`` and
    ``create_metric`` apply. ``enable_mcp`` decides whether a dataset gets its own
    ``query_dataset_<key>`` tool, not whether an agent may know it exists: gating
    this list on it hid all the bundled datasets from a metric-building agent
    (their tools are off by default) while those tools went on accepting them."""
    from .core import list_datasets
    from .registry import get_def

    items: list[DatasetListItem] = []
    for d in list_datasets():
        dfn = get_def(d["key"])
        if dfn is None or not _caller_may_read(dfn):
            continue
        queryable = dfn.enable_mcp and caller_may_use(dfn)
        items.append(
            {
                "key": d["key"],
                "label": d["label"],
                "description": d["description"],
                "query_tool": _tool_name(dfn.key) if queryable else None,
            }
        )
    return {"results": items}


def _caller_may_read(dfn: DatasetDef) -> bool:
    from apps.mcp.server import current_context

    from .registry import user_may_read, user_may_view_model

    user = getattr(current_context(), "user", None)
    return user_may_read(dfn, user) or (dfn.enable_mcp and caller_may_use(dfn) and user_may_view_model(dfn, user))
