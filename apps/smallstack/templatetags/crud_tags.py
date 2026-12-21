"""Template tags for SmallStack CRUD views."""

import datetime
import json
from typing import Any

from django import template
from django.db import models
from django.urls import reverse
from django.utils.safestring import SafeData, mark_safe

from apps.smallstack.crud import _resolve_transform_spec
from apps.smallstack.transforms import TRUNCATE_THRESHOLD

register = template.Library()


def _get_field_value(obj, field_name: str, field_transforms: dict, context=None, is_link_field: bool = False) -> Any:
    """Extract and format a field value from an object.

    Args:
        obj: The model instance.
        field_name: Name of the field to render.
        field_transforms: Dict of {field_name: transform_spec} from CRUDView.
        context: Template context (needed for timezone rendering).
        is_link_field: Whether this field is the clickable link column.
    """
    value = getattr(obj, field_name, "")

    # JSONField returns dicts/lists — serialize to string for display
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)

    # Use get_FOO_display() for choice fields
    display_method = getattr(obj, f"get_{field_name}_display", None)
    if display_method:
        value = display_method()
    # Friendly boolean display
    elif isinstance(value, bool):
        value = "\u2713" if value else "\u2014"
    elif value is None:
        value = "\u2014"
    # Auto-apply localtime for datetime fields when no explicit transform is set
    elif isinstance(value, datetime.datetime) and context is not None:
        if field_name not in field_transforms:
            from .theme_tags import localtime_tooltip

            value = mark_safe(localtime_tooltip(context, value, force_tooltip=True))

    # Apply transform (or legacy callable)
    spec = field_transforms.get(field_name)
    if spec is not None:
        transform, options = _resolve_transform_spec(spec)
        if transform is not None:
            if callable(transform) and not hasattr(transform, "inline"):
                # Legacy field_formatters callable: (value, obj) → str
                value = transform(value, obj)
            else:
                # Pass real template context directly — transforms can
                # access any context var they need (url_base, request, etc.)
                opts = {**options, "is_link_field": True} if is_link_field else options
                value = transform.inline(value, obj, field_name, context, **opts)

    return value


def _get_field_label(model, field_name: str) -> str:
    """Get the verbose_name for a model field, with fallback."""
    try:
        field = model._meta.get_field(field_name)
        return str(field.verbose_name).capitalize()
    except Exception:
        return field_name.replace("_", " ").capitalize()


# Default column widths by field type. `.crud-table` uses `table-layout: fixed`,
# so every column without a width gets an equal share of the row — which is
# why a ✓/— boolean column used to be as wide as an email column and the
# email got clipped. Compact types take a fixed pixel width; everything else
# stays unset and shares the remaining space. Pixel values (not %) so the
# mix never sums past the table width whatever the column count.
_COMPACT_WIDTHS: tuple[tuple[tuple[type, ...], str], ...] = (
    ((models.BooleanField,), "110px"),
    # DateTimeField before DateField — it is a subclass.
    ((models.DateTimeField,), "240px"),  # the local "Oct 28, 2026 8:00 PM EDT" plus 16px padding a side
    ((models.DateField,), "120px"),
    ((models.TimeField,), "100px"),
    ((models.DurationField,), "110px"),
    ((models.AutoField, models.IntegerField, models.FloatField, models.DecimalField), "100px"),
)


def _default_column_width(model, field_name: str) -> str | None:
    """Return a CSS width for a column whose field type is naturally compact, else None.

    Only concrete model fields get a default; properties and methods are left
    to share the free space. A CharField with `choices` renders a short label
    (status badges, kinds), so it is treated as compact too.
    """
    if model is None:
        return None
    try:
        field = model._meta.get_field(field_name)
    except Exception:
        return None
    if getattr(field, "is_relation", False) or getattr(field, "primary_key", False):
        # FK/M2M render as str(obj) — unknown width. The pk is usually short
        # but is a common link column, so leave it free too.
        return None
    if getattr(field, "choices", None):
        return "130px"
    for classes, width in _COMPACT_WIDTHS:
        if isinstance(field, classes):
            return width
    return None


def _ns_reverse(url_name: str, namespace: str | None = None, **kwargs) -> str:
    """Reverse a URL name, prepending namespace if set."""
    if namespace:
        return reverse(f"{namespace}:{url_name}", **kwargs)
    return reverse(url_name, **kwargs)


#: The narrowest an unsized (or %-sized) column may get before the table scrolls
#: sideways instead: with `table-layout: fixed`, columns with a px width are paid
#: first and the rest split what's left — on a crowded table that was nothing
#: (a 1px "Blog" column on the posts list).
MIN_FREE_COLUMN_PX = 140


def _table_min_width(headers: list[dict[str, Any]], show_actions: bool, enable_bulk: bool) -> int:
    """The table's minimum width in px: every px-sized column at its size, every
    other at :data:`MIN_FREE_COLUMN_PX`, plus the checkbox and actions columns.
    The wrapper scrolls past it; the browser shares any slack as before."""
    total = 40 if enable_bulk else 0
    total += 120 if show_actions else 0
    for h in headers:
        width = str(h.get("width") or "")
        px = width[:-2] if width.endswith("px") else ""
        total += int(float(px)) if px.replace(".", "", 1).isdigit() else MIN_FREE_COLUMN_PX
    return total


#: The link column's share of the table when nothing says otherwise: the name
#: is what a row is found by, and with `table-layout: fixed` an unsized column
#: gets an equal slice, which left "Failed health che…" beside roomy short columns.
LINK_COLUMN_WIDTH = "240px"  # px, not %: a % column out-bids the unsized ones for the slack


def _build_sort_headers(
    list_fields: list[str],
    model,
    request,
    column_widths: dict | None = None,
    link_field: str | None = None,
    column_labels: dict | None = None,
) -> list[dict[str, Any]]:
    """Build header metadata with sort state for each column.

    Returns a list of dicts with keys: label, field_name, sortable,
    direction (asc/desc/None), next_ordering (the ?ordering= value to toggle to),
    width (optional CSS width: an explicit `column_widths` entry wins, else a
    type-derived default for compact fields — see `_default_column_width` —
    else, for the `link_field`, :data:`LINK_COLUMN_WIDTH`).
    """
    current_ordering = request.GET.get("ordering", "").strip() if request else ""
    current_field = current_ordering.lstrip("-")
    current_dir = None
    if current_ordering.startswith("-") and current_field:
        current_dir = "desc"
    elif current_field:
        current_dir = "asc"

    # Determine which fields are sortable (must be real model fields)
    model_field_names = {f.name for f in model._meta.get_fields()} if model else set()

    headers = []
    for field_name in list_fields:
        if column_labels and field_name in column_labels:
            label = str(column_labels[field_name])
        else:
            label = _get_field_label(model, field_name) if model else field_name.replace("_", " ").capitalize()
        sortable = field_name in model_field_names

        direction = None
        next_ordering = field_name  # default: first click → ascending
        if sortable and field_name == current_field:
            direction = current_dir
            if current_dir == "asc":
                next_ordering = f"-{field_name}"
            else:
                # desc → back to asc (two-state toggle)
                next_ordering = field_name

        header = {
            "label": label,
            "field_name": field_name,
            "sortable": sortable,
            "direction": direction,
            "next_ordering": next_ordering,
        }
        if column_widths and field_name in column_widths:
            header["width"] = column_widths[field_name]
        else:
            default_width = _default_column_width(model, field_name)
            if default_width:
                header["width"] = default_width
            elif field_name == link_field and len(list_fields) > 2:
                header["width"] = LINK_COLUMN_WIDTH
        headers.append(header)
    return headers


@register.inclusion_tag("smallstack/crud/includes/table.html", takes_context=True)
def crud_table(context):
    """Render a CRUD list table from context variables.

    Expects in context: object_list, list_fields, link_field, url_base,
    crud_actions, field_transforms.
    """
    from apps.smallstack.crud import Action

    object_list = context.get("object_list", [])
    list_fields = context.get("list_fields", [])
    link_field = context.get("link_field")
    url_base = context.get("url_base", "")
    crud_actions = context.get("crud_actions", [])
    field_transforms = context.get("field_transforms", {})
    url_namespace = context.get("url_namespace")
    request = context.get("request")
    enable_bulk = context.get("enable_bulk", False)

    # Resolve model from first object or from context
    model = object_list[0].__class__ if object_list else None

    # Build sortable headers
    crud_config = context.get("crud_config")
    column_widths = getattr(crud_config, "column_widths", None) if crud_config else None
    column_labels = getattr(crud_config, "column_labels", None) if crud_config else None
    wrap_fields = set(getattr(crud_config, "wrap_fields", None) or ()) if crud_config else set()
    headers = _build_sort_headers(
        list_fields, model, request, column_widths=column_widths, link_field=link_field, column_labels=column_labels
    )

    has_detail = Action.DETAIL in crud_actions
    has_update = Action.UPDATE in crud_actions
    has_delete = Action.DELETE in crud_actions
    show_actions = has_update or has_delete
    # The link_field column links to the detail view; when the CRUDView has no
    # DETAIL action, fall back to the edit view so the name stays clickable
    # (the common admin-list pattern: click a row to edit it).
    row_linkable = has_detail or has_update

    # Build rows
    rows = []
    for obj in object_list:
        cells = []
        for field_name in list_fields:
            is_link = field_name == link_field and row_linkable
            wrap = field_name in wrap_fields
            # Raw value for the title tooltip (before transforms add HTML). A
            # wrapped column shows its whole text, so it gets none; on the rest
            # table-resize.js keeps it only while the cell is actually clipped.
            raw = getattr(obj, field_name, "")
            if isinstance(raw, (dict, list)):
                title = json.dumps(raw, ensure_ascii=False)
            elif raw is None or wrap:
                title = ""
            else:
                display_method = getattr(obj, f"get_{field_name}_display", None)
                title = str(display_method()) if display_method else str(raw)
            value = _get_field_value(
                obj,
                field_name,
                field_transforms,
                context,
                is_link_field=is_link,
            )
            # A transform that words the value as plain text (not HTML) is what
            # the cell shows, so the tooltip says the same, not the stored form
            # (a report's periods read "Last month", not ["pmtd"]).
            if title and field_name in field_transforms and isinstance(value, str) and not isinstance(value, SafeData):
                title = value
            cells.append(
                {
                    "value": value,
                    "is_link": is_link,
                    "title": title,
                    "wrap": wrap,
                }
            )

        if has_detail:
            detail_url = _ns_reverse(f"{url_base}-detail", url_namespace, kwargs={"pk": obj.pk})
        elif has_update:
            detail_url = _ns_reverse(f"{url_base}-update", url_namespace, kwargs={"pk": obj.pk})
        else:
            detail_url = None

        # Per-row hook: a CRUDView may redirect the row link elsewhere (e.g. a
        # monitored-endpoint row → its status timeline instead of the edit form).
        if crud_config is not None:
            try:
                custom_link = crud_config.row_link_url(obj, request)
            except Exception:  # pragma: no cover — defensive
                custom_link = None
            if custom_link is not None:
                detail_url = custom_link

        # Only the actions this row allows: the edit and delete routes refuse
        # (403) a row the view's can_update / can_delete hooks say no to, so a
        # table that drew the icons anyway sent people to a door that won't open.
        def allowed(hook: str) -> bool:
            if crud_config is None:
                return True
            try:
                return bool(getattr(crud_config, hook)(obj, request))
            except Exception:  # pragma: no cover — defensive: a hook that raises hides the action
                return False

        actions = []
        if has_update and allowed("can_update"):
            actions.append(
                {
                    "url": _ns_reverse(f"{url_base}-update", url_namespace, kwargs={"pk": obj.pk}),
                    "label": "Edit",
                }
            )
        if has_delete and allowed("can_delete"):
            actions.append(
                {
                    "url": _ns_reverse(f"{url_base}-delete", url_namespace, kwargs={"pk": obj.pk}),
                    "label": "Delete",
                    "is_delete": True,
                }
            )

        # Per-row action filter — CRUDView subclasses can hide actions
        # for specific rows (e.g. suppress "Delete" on the current user's
        # own row in a User CRUDView). Default impl returns actions
        # unchanged. See CRUDView.row_actions for the contract.
        if crud_config is not None:
            try:
                actions = crud_config.row_actions(obj, request, actions)
            except Exception:  # pragma: no cover — defensive
                pass

        rows.append(
            {
                "pk": obj.pk,
                "cells": cells,
                "detail_url": detail_url,
                "actions": actions,
                "obj_name": str(obj),
            }
        )

    return {
        "headers": headers,
        "rows": rows,
        "show_actions": show_actions,
        "enable_bulk": enable_bulk,
        "table_min_width": _table_min_width(headers, show_actions, enable_bulk),
        # localStorage key for user-resized column widths (table-resize.js).
        # The field list is part of the key so a reordered/changed list_fields
        # never replays stale widths onto the wrong columns.
        "table_key": f"{url_base}:{','.join(list_fields)}",
    }


@register.inclusion_tag("smallstack/crud/includes/sortable_th.html", takes_context=True)
def sortable_th(context, field_name, label, target="#tab-content", include_selector="", align="", width=""):
    """Render a sortable <th> header for manual tables.

    Usage in templates:
        {% load crud_tags %}
        {% sortable_th "timestamp" "Time" target="#tab-content" %}
        {% sortable_th "hits" "Hits" align="right" width="90px" %}

    ``align="right"`` right-justifies the label to match a numeric column;
    ``width`` sets the column width (the table is ``table-layout: fixed``,
    so header widths are column widths).

    Reads ?ordering= from the current request to show sort direction.
    Clicking toggles asc ↔ desc (two-state).
    """
    request = context.get("request")
    current_ordering = request.GET.get("ordering", "").strip() if request else ""
    current_field = current_ordering.lstrip("-")

    direction = None
    next_ordering = field_name
    if field_name == current_field:
        if current_ordering.startswith("-"):
            direction = "desc"
            next_ordering = field_name  # back to asc
        else:
            direction = "asc"
            next_ordering = f"-{field_name}"

    # Build the URL preserving existing query params
    params = request.GET.copy() if request else {}
    params["ordering"] = next_ordering

    return {
        "label": label,
        "field_name": field_name,
        "direction": direction,
        "next_ordering": next_ordering,
        "hx_target": target,
        "hx_include": include_selector,
        "query_string": params.urlencode(),
        "align": align,
        "width": width,
    }


@register.simple_tag(takes_context=True)
def field_preview_url(context, url_base, obj, field_name):
    """Return the URL for a field preview endpoint.

    Usage: {% field_preview_url url_base obj "field_name" %}
    """
    return _ns_reverse(
        f"{url_base}-field-preview",
        context.get("url_namespace"),
        kwargs={"pk": obj.pk, "field_name": field_name},
    )


@register.inclusion_tag("smallstack/crud/includes/field_preview.html")
def field_preview(url_base, obj, field_name, threshold=None):
    """Render a truncated field value with click-to-preview trigger.

    Usage in any template:
        {% load crud_tags %}
        {% field_preview url_base obj "bio" %}
        {% field_preview url_base obj "notes" threshold=100 %}

    Like {% localtime_tooltip %} — a transformation tag you apply selectively.
    """
    threshold = threshold or TRUNCATE_THRESHOLD
    raw_value = getattr(obj, field_name, "")

    if isinstance(raw_value, (dict, list)):
        text = json.dumps(raw_value, ensure_ascii=False)
    elif raw_value is None:
        text = ""
    else:
        text = str(raw_value)

    needs_truncation = len(text) > threshold
    truncated = text[:threshold].rstrip() if needs_truncation else text

    preview_url = _ns_reverse(
        f"{url_base}-field-preview",
        namespace=None,
        kwargs={"pk": obj.pk, "field_name": field_name},
    )

    return {
        "text": truncated,
        "needs_truncation": needs_truncation,
        "preview_url": preview_url,
    }


@register.simple_tag(takes_context=True)
def field_transform(context, obj, field_name, transform_name, url_base=None, **options):
    """Apply a named transform to a field for standalone use in templates.

    Usage:
        {% load crud_tags %}
        {% field_transform obj "bio" "preview" %}
        {% field_transform obj "bio" "preview" threshold=100 %}
        {% field_transform obj "bio" "preview" url_base="manage/tickets" %}
    """
    if url_base is not None:
        context = context.new({"url_base": url_base})
    field_transforms = {field_name: (transform_name, options) if options else transform_name}
    return _get_field_value(obj, field_name, field_transforms, context)


@register.filter
def ns(base_name, namespace):
    """Build the correct Explorer URL name for the current site context.

    In custom CRUD templates that may be rendered by either the root Explorer
    or a namespaced child site, use this instead of hardcoding URL names::

        {% load crud_tags %}
        {% url "construction/client-list"|ns:url_namespace %}

    Root explorer (url_namespace is None/empty): prepends ``explorer/``
    → ``explorer/construction/client-list``

    Child site (url_namespace is e.g. ``"estimating"``): prepends namespace
    → ``estimating:construction/client-list``
    """
    if namespace:
        return f"{namespace}:{base_name}"
    return f"explorer/{base_name}"


@register.inclusion_tag("smallstack/crud/includes/form.html", takes_context=True)
def crud_form(context):
    """Render a styled CRUD form from context.

    Usage in templates:
        {% crud_form %}           — renders all fields with SmallStack styling

    Expects in context: form.
    """
    return {"form": context.get("form")}


@register.inclusion_tag("smallstack/crud/includes/detail_table.html", takes_context=True)
def crud_detail(context):
    """Render a CRUD detail table from context variables.

    Expects in context: object, detail_fields, field_transforms.
    """
    obj = context.get("object")
    detail_fields = context.get("detail_fields", [])
    field_transforms = context.get("field_transforms", {})

    rows = []
    if obj:
        model = obj.__class__
        for field_name in detail_fields:
            label = _get_field_label(model, field_name)
            value = _get_field_value(obj, field_name, field_transforms, context)
            rows.append({"label": label, "value": value})

    return {"detail_rows": rows}


@register.simple_tag(takes_context=True)
def row_version_input(context, obj):
    """The hidden input carrying ``obj``'s row version, for an edit page that
    isn't a CRUDView's (row_versions.py): the version first read, kept when the
    page is shown again after a refused save. Nothing for an unsaved row."""
    from django.utils.html import format_html

    from apps.smallstack import row_versions

    if obj is None or getattr(obj, "pk", None) is None:
        return ""
    request = context.get("request")
    version = (row_versions.posted(request) if request is not None else None) or row_versions.version_of(obj)
    return format_html('<input type="hidden" name="{}" value="{}">', row_versions.FORM_INPUT, version)

