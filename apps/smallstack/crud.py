"""Reusable CRUD library for SmallStack.

Generates Django generic CBVs + URL patterns from a single config class.

Usage:
    from apps.smallstack.crud import CRUDView, Action
    from apps.smallstack.mixins import StaffRequiredMixin

    class UserCRUDView(CRUDView):
        model = User
        fields = ["username", "email", "first_name", "last_name"]
        list_fields = ["username", "email"]
        url_base = "manage/users"
        paginate_by = 25
        mixins = [StaffRequiredMixin]

    # In urls.py:
    urlpatterns = [
        *UserCRUDView.get_urls(),
    ]
"""

import enum
import json
import logging
import warnings
from typing import Any

from django import forms
from django.contrib import messages
from django.contrib.admin.models import LogEntry
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured, PermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Model, ProtectedError, Q, QuerySet, RestrictedError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect as _redirect
from django.urls import path, reverse
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    UpdateView,
)

from . import transforms as _transforms
from .audit import ADDITION, CHANGE, DELETION, log_action
from .exceptions import Refusal
from .model_permissions import PermissionGate, has_model_permission, passes_gate
from .pagination import TotalOrderPaginator, total_order
from .token_groups import is_limited

logger = logging.getLogger(__name__)

# Cap on how many row IDs a single bulk-action log line embeds in `extra`. The
# count in the message text is always exact; this just bounds how large one
# log/console line can get for a bulk action against thousands of rows.
_BULK_LOG_ID_CAP = 200

# ---------------------------------------------------------------------------
# Field preview helpers (delegated to transforms module)
# ---------------------------------------------------------------------------

# Re-export for backward compatibility — callers importing from crud.py still work.
_detect_format = _transforms._detect_format
_render_json_preview = _transforms._render_json_preview
_render_markdown_preview = _transforms._render_markdown_preview


class Action(enum.Enum):
    LIST = "list"
    CREATE = "create"
    DETAIL = "detail"
    UPDATE = "update"
    DELETE = "delete"


class BulkAction(enum.Enum):
    DELETE = "delete"
    UPDATE = "update"


#: The Django model permission each action needs when ``model_permissions`` is on.
ACTION_PERMISSION = {
    Action.LIST: "view",
    Action.DETAIL: "view",
    Action.CREATE: "add",
    Action.UPDATE: "change",
    Action.DELETE: "delete",
}
BULK_ACTION_PERMISSION = {BulkAction.DELETE: "delete", BulkAction.UPDATE: "change"}
#: The single action a bulk action repeats; the view must offer it.
BULK_ACTION_REQUIRES = {BulkAction.DELETE: Action.DELETE, BulkAction.UPDATE: Action.UPDATE}


def _audit_web_write(request, obj, action_flag: int, message: str = "") -> None:
    """Audit one write made through a generated HTML page. Never raises.

    REST, MCP, ``sc`` and the bulk views always wrote a ``LogEntry``; the
    create, edit and delete pages wrote none, so the commonest way to change a
    row left no history. ``message`` uses Django admin's JSON change-message
    format, so the entry reads the same in Django admin's own history.
    """
    user = getattr(request, "user", None)
    if getattr(user, "pk", None) is None:
        return
    try:
        log_action(user, obj, action_flag, message)
    except Exception:
        logger.exception("Audit of %s pk=%s failed", type(obj).__name__, obj.pk)


def _change_message(form, *, add: bool) -> str:
    from django.contrib.admin.utils import construct_change_message

    return json.dumps(construct_change_message(form, [], add))


# ---------------------------------------------------------------------------
# Internal base view classes
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# List search & filter helpers (shared between HTML and API views)
# ---------------------------------------------------------------------------


#: Django admin's ``search_fields`` prefixes and the lookup each one means.
#: ``@`` (full-text) has no portable lookup, so it falls back to a substring
#: match; the ranked full-text search is ``enable_search``.
_SEARCH_PREFIX_LOOKUPS = {"^": "istartswith", "=": "iexact", "@": "icontains"}


def split_search_field(entry: str) -> tuple[str, str]:
    """``"^name"`` → ``("name", "istartswith")``; ``"email"`` → ``("email", "icontains")``.

    ``search_fields`` takes Django admin's prefixes, so a ModelAdmin's list
    means the same here as in Django admin.
    """
    lookup = _SEARCH_PREFIX_LOOKUPS.get(entry[:1])
    if lookup:
        return entry[1:], lookup
    return entry, "icontains"


def _apply_list_search(qs, request: HttpRequest, crud_config) -> QuerySet:
    """Apply ?q= text search to a queryset using configured search_fields.

    Text fields use __icontains.  Date/DateTime fields use smart date
    matching: "2026" → year, "2026-03" → year+month, "2026-03-15" → exact date.
    """
    import re

    from django.db import models as _m
    from django.db.models import Q

    search_fields = crud_config._resolve_search_fields()
    if not search_fields:
        return qs
    q = request.GET.get("q", "").strip()
    if not q:
        return qs

    # Pre-parse the query for date-like patterns
    date_filters: dict[str, Any] | None = None
    if re.fullmatch(r"\d{4}", q):
        date_filters = {"__year": int(q)}
    elif re.fullmatch(r"\d{4}-\d{1,2}", q):
        parts = q.split("-")
        date_filters = {"__year": int(parts[0]), "__month": int(parts[1])}
    elif re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", q):
        date_filters = {"__date": q}

    query = Q()
    for entry in search_fields:
        field, lookup = split_search_field(entry)
        try:
            model_field = crud_config.model._meta.get_field(field.split("__")[0])
        except Exception:
            model_field = None

        if isinstance(model_field, (_m.DateField, _m.DateTimeField)):
            if date_filters:
                field_q = Q()
                for suffix, val in date_filters.items():
                    field_q &= Q(**{f"{field}{suffix}": val})
                query |= field_q
        else:
            query |= Q(**{f"{field}__{lookup}": q})

    return qs.filter(query)


def _field_is_orderable(qs, field_path: str) -> bool:
    """Whether ``qs`` can actually be ordered by ``field_path``.

    Handles ``pk``, FK traversal (``category__name``), and query annotations.
    Returns False for computed / property columns that aren't DB fields — so a
    misconfigured ``ordering_fields`` (e.g. a display-only ``price_display``)
    degrades to "no sort" instead of raising ``FieldError`` when the queryset is
    evaluated (which would surface as a 500).
    """
    if field_path in qs.query.annotations:
        return True
    model = qs.model
    parts = field_path.split("__")
    for i, part in enumerate(parts):
        if part == "pk":
            field = model._meta.pk
        else:
            try:
                field = model._meta.get_field(part)
            except FieldDoesNotExist:
                return False
        if i < len(parts) - 1:  # more segments → must be a relation to keep walking
            model = getattr(field, "related_model", None)
            if model is None:
                return False
    return True


def _is_text_field(qs, field_path: str) -> bool:
    """Whether ``field_path`` on ``qs`` holds text (a Char/Text/Slug/Email/URL
    field, through FK hops, or a text-typed annotation) — what sorts
    case-insensitively."""
    from django.db.models import CharField, TextField

    annotation = qs.query.annotations.get(field_path)
    if annotation is not None:
        try:
            return isinstance(annotation.output_field, (CharField, TextField))
        except Exception:  # noqa: BLE001 — an unresolvable output type sorts as before
            return False
    model = qs.model
    field = None
    for part in field_path.split("__"):
        if model is None:
            return False
        try:
            field = model._meta.pk if part == "pk" else model._meta.get_field(part)
        except FieldDoesNotExist:
            return False
        model = getattr(field, "related_model", None)
    # CharField covers SlugField, EmailField and URLField; choices fields sort by
    # their stored value, which is what an admin list shows unless transformed.
    return isinstance(field, (CharField, TextField)) and not getattr(field, "is_relation", False)


def _apply_ordering_fields(qs, ordering: str, allowed: set[str]) -> QuerySet:
    """Apply comma-separated ordering fields to a queryset.

    Each field may be prefixed with ``-`` for descending.  Fields not in
    *allowed*, or not actually orderable on the model (e.g. a computed column a
    caller mistakenly listed in ``ordering_fields``), are silently ignored —
    matching the Django/DRF convention and keeping a bad sort from 500-ing.

    Text columns sort **case-insensitively** ("alpha" beside "Alpha", not after
    "Zeta" as a byte-order sort puts it), with the raw value as a tie-break so
    the order stays stable. Every list sorts through here: the HTML CRUD lists,
    the REST API and MCP, and dataset rows (the browser, the drill-down modal).
    """
    from django.db.models import F
    from django.db.models.functions import Lower

    validated: list[Any] = []
    for part in ordering.split(","):
        part = part.strip()
        field = part.lstrip("-")
        if not (field in allowed and _field_is_orderable(qs, field)):
            continue
        if _is_text_field(qs, field):
            desc = part.startswith("-")
            validated.append(Lower(field).desc() if desc else Lower(field).asc())
            validated.append(F(field).desc() if desc else F(field).asc())
        else:
            validated.append(part)
    if validated:
        # The primary key breaks any remaining tie, so pages of this order are
        # disjoint on Postgres (evaluation 56, P1-7).
        return total_order(qs.order_by(*validated))
    return qs


def _apply_ordering(qs, request: HttpRequest, crud_config) -> QuerySet:
    """Apply ?ordering= sort to a queryset using list_fields as allowed fields.

    The allowed set is derived from ``ordering_fields`` (if set) or
    ``list_fields``, restricted to real model fields (computed/transform-only
    columns are excluded).
    """
    ordering = request.GET.get("ordering", "").strip()
    if not ordering:
        # Paginating an unordered queryset can repeat or skip rows between
        # pages (Django's UnorderedObjectListWarning) — e.g. the custom User
        # model has no Meta.ordering. Fall back to a stable pk order.
        return qs if qs.ordered else qs.order_by("pk")

    # Build allowed set: ordering_fields override, else list_fields filtered to model fields
    allowed = set(getattr(crud_config, "ordering_fields", None) or [])
    if not allowed:
        model_field_names = {f.name for f in crud_config.model._meta.get_fields()}
        allowed = {f for f in crud_config._get_list_fields() if f in model_field_names}

    return _apply_ordering_fields(qs, ordering, allowed)


def _filter_annotated_column(qs, field_name: str, annotation, value: str) -> QuerySet:
    """Apply one filter to an annotated (computed) column.

    Mirrors the model-field branches in :func:`_apply_list_filters`, typed from
    the annotation's ``output_field``: booleans accept true/1/yes and
    false/0/no, date/datetime take the same presets, and everything else is an
    **exact** match — the pipeline's own default (see its final
    ``qs.filter(**{field_name: value})``), and the right reading for computed
    columns, which are overwhelmingly categorical: bands, routes, flags.

    An annotation whose ``output_field`` Django can't infer still filters
    exactly; an unparseable bool/date value narrows nothing rather than raising
    (absent-not-error, as elsewhere in this pipeline).
    """
    from datetime import timedelta

    from django.db import models as _m
    from django.utils import timezone

    try:
        output_field = annotation.output_field
    except Exception:  # noqa: BLE001 — mixed-type expression; fall through to exact
        output_field = None

    if isinstance(output_field, _m.BooleanField):
        lowered = value.lower()
        if lowered in ("true", "1", "yes"):
            return qs.filter(**{field_name: True})
        if lowered in ("false", "0", "no"):
            return qs.filter(**{field_name: False})
        return qs

    if isinstance(output_field, (_m.DateField, _m.DateTimeField)):
        today = timezone.localdate()
        prefix = (
            f"{field_name}__date"
            if isinstance(output_field, _m.DateTimeField)
            else field_name
        )
        if value == "today":
            return qs.filter(**{prefix: today})
        if value == "yesterday":
            return qs.filter(**{prefix: today - timedelta(days=1)})
        if value == "week":  # the 7 days ending today — the same days as the period "last_7"
            return qs.filter(**{f"{prefix}__gte": today - timedelta(days=6), f"{prefix}__lte": today})
        if value == "month":
            return qs.filter(**{f"{prefix}__month": today.month, f"{prefix}__year": today.year})
        if value == "year":
            return qs.filter(**{f"{prefix}__year": today.year})
        return qs

    return qs.filter(**{field_name: value})


def _apply_list_filters(qs, request: HttpRequest, crud_config) -> QuerySet:
    """Apply query-param filters to a queryset using configured filter_fields."""
    from datetime import timedelta

    from django.utils import timezone

    filter_fields = crud_config._resolve_filter_fields()
    if not filter_fields:
        return qs
    for field_name in filter_fields:
        value = request.GET.get(field_name, "").strip()
        if not value:
            continue
        # Per-field override. A CRUDView whose stored column is not the value the
        # rest of the page reasons about (approvals: an overdue row's `status` is
        # still "pending" until a sweep flips it) must be able to make the filter
        # agree with its own stat cards, or the page contradicts itself.
        # getattr, not a direct call: `crud_config` is duck-typed — datasets passes
        # a `_ConfigAdapter` that implements only the list-filter surface.
        _override = getattr(crud_config, "apply_filter", None)
        overridden = _override(qs, field_name, value, request) if _override else NotImplemented
        if overridden is not NotImplemented:
            qs = overridden
            continue
        try:
            model_field = crud_config.model._meta.get_field(field_name)
        except Exception:
            # Not a model field — but it may still be a REAL column on this
            # queryset: an annotation. Datasets' computed columns
            # (``columns=[("hours_band", "str")]``) are exactly that, and
            # dropping the filter here silently returned EVERY row — the
            # dangerous failure for an analytical surface, where a tile
            # labelled "business hours" then shows all hours with no error.
            # Only *declared* filter fields reach this loop, so an annotation
            # here was deliberately made filterable by its author; a genuinely
            # unknown key is still tolerated-and-ignored as before.
            annotation = qs.query.annotations.get(field_name)
            if annotation is None:
                continue
            qs = _filter_annotated_column(qs, field_name, annotation, value)
            continue
        from django.db import models as _m

        if value == EMPTY_FILTER_VALUE:  # the "(empty)" choice: no value
            empty = Q(**{f"{field_name}__isnull": True})
            if isinstance(model_field, (_m.CharField, _m.TextField)):
                empty |= Q(**{field_name: ""})
            qs = qs.filter(empty)
            continue

        # Boolean fields: accept true/false/1/0
        if isinstance(model_field, _m.BooleanField):
            if value.lower() in ("true", "1", "yes"):
                qs = qs.filter(**{field_name: True})
            elif value.lower() in ("false", "0", "no"):
                qs = qs.filter(**{field_name: False})
            continue

        # Date/DateTime fields: preset filters
        if isinstance(model_field, (_m.DateField, _m.DateTimeField)):
            today = timezone.localdate()
            is_datetime = isinstance(model_field, _m.DateTimeField)
            lookup_prefix = f"{field_name}__date" if is_datetime else field_name
            if value == "today":
                qs = qs.filter(**{lookup_prefix: today})
            elif value == "yesterday":
                qs = qs.filter(**{lookup_prefix: today - timedelta(days=1)})
            elif value == "week":  # the 7 days ending today — the same days as the period "last_7"
                qs = qs.filter(**{f"{lookup_prefix}__gte": today - timedelta(days=6), f"{lookup_prefix}__lte": today})
            elif value == "month":
                qs = qs.filter(**{f"{lookup_prefix}__month": today.month, f"{lookup_prefix}__year": today.year})
            elif value == "year":
                qs = qs.filter(**{f"{lookup_prefix}__year": today.year})
            continue

        # Text-type fields: use icontains for substring matching
        if isinstance(model_field, (_m.CharField, _m.TextField)):
            meta = _build_filter_meta(crud_config.model, field_name)
            if meta and meta["type"] == "text":
                qs = qs.filter(**{f"{field_name}__icontains": value})
                continue

        qs = qs.filter(**{field_name: value})
    return qs


def _admin_list_filters(request: HttpRequest, crud_config, params: dict[str, list[str]]) -> list[Any]:
    """Instances of the ``SimpleListFilter`` classes in ``admin_class.list_filter``,
    bound to ``params`` as Django admin binds them (a value per parameter_name)."""
    classes = crud_config._admin_filter_classes() if hasattr(crud_config, "_admin_filter_classes") else []
    if not classes:
        return []
    model_admin = crud_config._admin_instance()
    return [f(request, dict(params), crud_config._model(), model_admin) for f in classes]


def _apply_admin_filters(qs, request: HttpRequest, crud_config, params: dict[str, list[str]] | None = None) -> QuerySet:
    """Narrow ``qs`` by the ModelAdmin's ``SimpleListFilter`` classes.

    Each filter's ``queryset()`` runs as in Django admin: always, with its value
    (or ``None``) from ``params`` (default: the request's query string). A
    filter that answers ``None`` leaves the queryset as it was.
    """
    if params is None:
        params = {k: request.GET.getlist(k) for k in request.GET}
    for list_filter in _admin_list_filters(request, crud_config, params):
        narrowed = list_filter.queryset(request, qs)
        if narrowed is not None:
            qs = narrowed
    return qs


# Query params that are *not* filters: they change how the same result set is
# paged, ordered or drawn, or they are internal markers. A list that comes back
# empty while only these are present is genuinely empty, not filtered-to-empty,
# so the empty state must offer "create the first one" rather than "clear your
# filters" (see _has_active_filters).
NON_FILTER_QUERY_PARAMS = frozenset(
    {
        "page",
        "page_size",
        "per_page",
        "ordering",
        "display",
        "_notification",
        "format",
        "expand",
    }
)


def _has_active_filters(request: HttpRequest, crud_config) -> bool:
    """True when the request narrows the list with a real search or filter.

    Deliberately *not* ``request.GET.urlencode``: that is truthy for pagination,
    ordering, the display toggle and the ``?_notification=`` marker the bell
    click-through appends, none of which narrow anything. The view already knows
    its own ``search_fields``/``filter_fields``, so ask those instead, and treat
    an unknown param as a filter only if it is not on the known-inert list (a
    downstream ``get_list_queryset`` may read its own params).
    """
    if request.GET.get("q", "").strip():
        return True
    filter_fields = set(crud_config._resolve_filter_fields())
    for key, value in request.GET.lists():
        if key in NON_FILTER_QUERY_PARAMS or key == "q":
            continue
        if key in filter_fields and any(v.strip() for v in value):
            return True
        if key not in filter_fields and any(v.strip() for v in value):
            # Unknown, non-inert param — a custom scoper may act on it.
            return True
    return False


def _build_toolbar_context(request: HttpRequest, crud_config, scoped_qs=None) -> dict[str, Any]:
    """Build context dict for the list toolbar template.

    The toolbar shows when search_fields or filter_fields are configured.
    """
    search_fields = crud_config._resolve_search_fields()
    filter_fields = crud_config._resolve_filter_fields()
    admin_filters = _admin_list_filters(request, crud_config, {k: request.GET.getlist(k) for k in request.GET})
    if not search_fields and not filter_fields and not admin_filters:
        return {"show_toolbar": False, "toolbar_filters": [], "toolbar_has_active_filter": False}

    # Build filter metadata for the template
    filters = []
    for field_name in filter_fields:
        meta = _build_filter_meta(crud_config.model, field_name, queryset=scoped_qs)
        if meta:
            meta["current_value"] = request.GET.get(field_name, "")
            filters.append(meta)
    # A ModelAdmin's SimpleListFilter: its own title and lookups(), as in Django admin.
    for list_filter in admin_filters:
        filters.append(
            {
                "name": list_filter.parameter_name,
                "label": str(list_filter.title).capitalize(),
                "type": "choice",
                "choices": [("", "All")] + [(str(v), str(label)) for v, label in list_filter.lookup_choices],
                "current_value": request.GET.get(list_filter.parameter_name, ""),
            }
        )

    has_active_filter = any(f["current_value"] for f in filters)

    # Build a helpful search placeholder
    search_placeholder = "Search..."
    if search_fields:
        field_labels = []
        for f in search_fields[:3]:
            clean = split_search_field(f)[0].replace("__", " ").replace("_", " ")
            field_labels.append(clean)
        search_placeholder = f"Search {', '.join(field_labels)}..."

    return {
        "show_toolbar": True,
        "toolbar_search_fields": search_fields,
        "toolbar_search_query": request.GET.get("q", ""),
        "toolbar_search_placeholder": search_placeholder,
        "toolbar_filters": filters,
        "toolbar_has_active_filter": has_active_filter,
    }


#: A filter dropdown's "(empty)" choice: the value that means "has no value"
#: (NULL, or ``""`` on a text column). ``""`` itself is "All", so a blank value
#: can't be offered as a choice of its own.
EMPTY_FILTER_VALUE = "__empty__"
EMPTY_FILTER_LABEL = "(empty)"


def _build_filter_meta(
    model, field_name: str, *, queryset=None, fk_ceiling: int | None = None
) -> dict[str, Any] | None:
    """Build filter widget metadata for a single field.

    ``queryset`` must be the **tenancy-scoped** list queryset *before* the
    request's own filters are applied. It bounds the choices offered for a
    ForeignKey (and for a low-cardinality plain column) to values reachable
    from rows this viewer may see. Passing it is what keeps the filter bar from
    enumerating other tenants' rows; passing a queryset that already has the
    GET filters applied would instead collapse each dropdown to the value
    currently selected. ``None`` means "no row context" and yields an
    All-only FK dropdown rather than the whole related table.
    """
    from django.db import models as _m

    try:
        field = model._meta.get_field(field_name)
    except Exception:
        return None

    meta: dict[str, Any] = {
        "name": field_name,
        "label": str(getattr(field, "verbose_name", field_name)).capitalize(),
    }

    # Date/DateTime fields → preset dropdown
    if isinstance(field, (_m.DateField, _m.DateTimeField)):
        meta["type"] = "choice"
        meta["is_date"] = True
        meta["choices"] = [
            ("", "All"),
            ("today", "Today"),
            ("yesterday", "Yesterday"),
            ("week", "Past 7 days"),
            ("month", "This month"),
            ("year", "This year"),
        ]
        return meta

    # Boolean fields → toggle (All / Yes / No)
    if isinstance(field, (_m.BooleanField,)):
        meta["type"] = "boolean"
        meta["choices"] = [("", "All"), ("true", "Yes"), ("false", "No")]
        return meta

    # Choice fields → dropdown
    if field.choices:
        choices = [("", "All")]
        for val, label in field.flatchoices:
            choices.append((str(val), str(label)))
        meta["type"] = "choice"
        meta["choices"] = choices
        return meta

    # ForeignKey → dropdown of related objects (capped at 100)
    if isinstance(field, _m.ForeignKey):
        related_model = field.related_model
        meta["type"] = "choice"
        try:
            # Derived from the rows the viewer can actually see, NOT from
            # `related_model.objects.all()`. The unscoped version rendered
            # every related row's __str__ to anyone who could load the list:
            # on a tenancy-scoped CRUDView (the documented pattern in
            # building-a-user-facing-site.md) that is a cross-tenant
            # disclosure — a "User" filter on a per-user list enumerated every
            # username on the installation. It is also simply more useful this
            # way: the dropdown offers the values present in your data.
            if queryset is None:
                meta["choices"] = [("", "All")]
                return meta
            cap = fk_ceiling if fk_ceiling is not None else 100
            ids = list(
                queryset.exclude(**{f"{field_name}__isnull": True})
                .values_list(field_name, flat=True)
                .distinct()
                .order_by()[: cap + 1]
            )
            if fk_ceiling is not None and len(ids) > fk_ceiling:
                # Past the ceiling a dropdown would hold only some of the rows:
                # offer the related row's key in a box instead.
                pk = related_model._meta.pk
                meta["type"] = "number" if isinstance(pk, (_m.AutoField, _m.IntegerField)) else "text"
                meta["placeholder"] = "id…"
                return meta
            ids = ids[:cap]
            choices = [("", "All")]
            for obj in related_model._default_manager.filter(pk__in=ids):
                choices.append((str(obj.pk), str(obj)))
            meta["choices"] = choices
            return meta
        except Exception:
            return None

    # Integer/text fields with limited distinct values → dropdown
    try:
        # Same reasoning as the ForeignKey branch: distinct values of a column
        # across the WHOLE table leak the shape of other tenants' rows.
        source = model.objects.all() if queryset is None else queryset
        distinct_count = source.values(field_name).distinct().count()
        if distinct_count <= 30:
            values = source.values_list(field_name, flat=True).distinct().order_by(field_name)[:30]
            choices = [("", "All")]
            empty = False
            for val in values:
                if val is None or val == "":
                    # "" can't be a choice of its own (it's "All"): blanks and
                    # NULLs are one "(empty)" choice instead.
                    empty = True
                    continue
                choices.append((str(val), str(val)))
            if empty:
                choices.append((EMPTY_FILTER_VALUE, EMPTY_FILTER_LABEL))
            meta["type"] = "choice"
            meta["choices"] = choices
            return meta
    except Exception:
        pass

    # Fallback: text input filter
    meta["type"] = "text"
    return meta


def _mixin_permissions_required(mixins: list[Any]) -> list[tuple[str, ...]]:
    """The ``permission_required`` of each plain ``PermissionRequiredMixin``
    in ``mixins``, as Django reads it (a string or an iterable of them)."""
    from django.contrib.auth.mixins import PermissionRequiredMixin

    out: list[tuple[str, ...]] = []
    for m in mixins:
        if not (isinstance(m, type) and issubclass(m, PermissionRequiredMixin)) or _mixin_narrows_unseen(m):
            continue
        perms = getattr(m, "permission_required", None)
        if perms:
            out.append((perms,) if isinstance(perms, str) else tuple(perms))
    return out


def _mixin_narrows_unseen(mixin: Any) -> bool:
    """Whether ``mixin`` decides access with logic only a running view can
    evaluate: its own ``test_func`` or ``get_test_func``, a ``has_permission`` /
    ``get_permission_required`` other than ``PermissionRequiredMixin``'s, or a
    ``dispatch`` other than Django's own auth mixins' (a ``dispatch`` can refuse
    anyone, and nothing off the page runs it).

    A mixin settles the question itself with a class attribute
    ``narrows_access``: ``False`` for one whose overrides never refuse anyone
    (a ``dispatch`` that only sets something up), ``True`` to force it.
    """
    from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin, UserPassesTestMixin
    from django.views.generic import View

    from .mixins import StaffRequiredMixin

    if not isinstance(mixin, type):
        return False
    declared = getattr(mixin, "narrows_access", None)
    if isinstance(declared, bool):
        return declared
    test_func = getattr(mixin, "test_func", None)
    if test_func is not None and test_func not in (StaffRequiredMixin.test_func, UserPassesTestMixin.test_func):
        return True
    get_test_func = getattr(mixin, "get_test_func", None)
    if get_test_func is not None and get_test_func is not UserPassesTestMixin.get_test_func:
        return True
    dispatch = getattr(mixin, "dispatch", None)
    known_dispatch = (
        View.dispatch,
        LoginRequiredMixin.dispatch,
        UserPassesTestMixin.dispatch,
        PermissionRequiredMixin.dispatch,
    )
    if dispatch is not None and dispatch not in known_dispatch:
        return True
    if issubclass(mixin, PermissionRequiredMixin):
        return (
            mixin.has_permission is not PermissionRequiredMixin.has_permission
            or mixin.get_permission_required is not PermissionRequiredMixin.get_permission_required
        )
    return False


def _mixin_gates_an_action(mixin: Any, view_wide: list[Any]) -> bool:
    """Whether a ``view_mixins`` entry refuses someone the view-wide ``mixins``
    (``view_wide``) admit. The off-page surfaces check the view-wide mixins
    for every action and never run ``view_mixins``, so any of these gates an
    action they can't see: a mixin that narrows unseen, a plain
    ``PermissionRequiredMixin``, or a staff / login check the view doesn't
    already make everywhere."""
    from django.contrib.auth.mixins import AccessMixin, LoginRequiredMixin, PermissionRequiredMixin

    from .mixins import StaffRequiredMixin

    if not isinstance(mixin, type) or not issubclass(mixin, AccessMixin) and not _mixin_narrows_unseen(mixin):
        return False
    if _mixin_narrows_unseen(mixin):
        return True
    if getattr(mixin, "narrows_access", None) is False:
        return False
    if issubclass(mixin, PermissionRequiredMixin):
        return bool(getattr(mixin, "permission_required", None))

    def _wide(kind: type) -> bool:
        return any(isinstance(m, type) and issubclass(m, kind) for m in view_wide)

    if issubclass(mixin, StaffRequiredMixin):
        return not _wide(StaffRequiredMixin)
    if issubclass(mixin, LoginRequiredMixin):
        return not (_wide(LoginRequiredMixin))
    return False


class _CRUDContextMixin:
    """Injects CRUD metadata into template context for all generated views."""

    crud_config: type["CRUDView"]  # injected by CRUDView._make_view() on every generated view

    # The Django model permission this view needs when the CRUDView sets
    # ``model_permissions``. Checked after the auth mixins, which sit ahead of
    # this class in the MRO, so an anonymous visitor still gets the login redirect.
    _model_permission = "view"

    def dispatch(self, request, *args, **kwargs):
        cfg = self.crud_config
        missing = cfg.missing_permission(request)
        if missing:
            raise Refusal(f"You don't have {missing}.")
        if not cfg.has_model_permission(request, self._model_permission):
            raise Refusal(f"You need the {self._model_permission} permission for this.")
        return super().dispatch(request, *args, **kwargs)  # type: ignore[misc]

    # Reserved context variable names that Django's auth/template system uses.
    # If the model's default context_object_name would collide, we prefix it.
    _RESERVED_CONTEXT_NAMES = {"user", "request", "messages", "perms"}

    def get_context_object_name(self, obj):
        name = super().get_context_object_name(obj)
        if name in self._RESERVED_CONTEXT_NAMES:
            return f"crud_{name}"
        return name

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cfg = self.crud_config
        url_base = cfg._get_url_base()
        meta = cfg.model._meta
        # Buttons and row actions follow what this user may do, so a page never
        # offers an Edit or Delete that answers 403.
        actions = cfg.permitted_actions(self.request)
        bulk_actions = cfg.permitted_bulk_actions(self.request)
        context.update(
            {
                "crud_config": cfg,
                "object_verbose_name": str(meta.verbose_name).capitalize(),
                "object_verbose_name_plural": str(meta.verbose_name_plural).capitalize(),
                "url_base": url_base,
                "url_namespace": cfg.namespace,
                "list_fields": cfg._get_list_columns(),
                "detail_fields": cfg._get_detail_fields(),
                "link_field": cfg._get_link_field(),
                "crud_actions": actions,
                "field_transforms": cfg._get_effective_transforms(),
                # Legacy keys for backward compat with custom templates
                "field_formatters": cfg.field_formatters,
                "preview_fields": cfg.preview_fields,
                # Bulk operations
                "enable_bulk": bool(bulk_actions),
                "bulk_actions": [a.value for a in bulk_actions],
                "bulk_url": cfg._reverse(f"{url_base}-bulk") if bulk_actions else "",
            }
        )
        if cfg.enable_history and Action.DETAIL in cfg.actions:
            obj = getattr(self, "object", None)
            if obj is not None and getattr(obj, "pk", None) is not None:
                context["history_url"] = cfg._reverse(f"{url_base}-history", kwargs={"pk": obj.pk})
        # Optional parent breadcrumb: (label, url_name) tuple
        if cfg.breadcrumb_parent:
            label, url_name = cfg.breadcrumb_parent
            context["breadcrumb_parent_label"] = label
            context["breadcrumb_parent_url_name"] = url_name
        if Action.CREATE in actions:
            context["create_view_url"] = cfg._reverse(f"{url_base}-create")
        if Action.LIST in cfg.actions:
            context["list_view_url"] = cfg._reverse(f"{url_base}-list")
            list_name = f"{url_base}-list"
            if cfg.namespace:
                list_name = f"{cfg.namespace}:{list_name}"
            context["list_view_url_name"] = list_name
        return context


class _CRUDObjectPermissionMixin:
    """Routes every generated single-object fetch through ``check_object_permission``.

    Mixed into all five single-object bases (detail, update, delete, field
    preview, related tab). Without it, a CRUDView that expresses ownership by
    overriding one base's ``get_object`` protects exactly that base — the
    related-tab and field-preview routes stay wide open, which is a live
    cross-user disclosure on any view that opts out of ``get_detail_queryset``.
    """

    crud_config: type["CRUDView"]

    def get_object(self, queryset=None):
        obj = super().get_object(queryset)  # type: ignore[misc]
        self.crud_config.check_object_permission(obj, self.request)  # type: ignore[attr-defined]
        return obj


class _CRUDListBase(_CRUDContextMixin, ListView):
    # Pages in an order without ties, so Postgres never repeats or skips a row
    # between pages (evaluation 56, P1-7).
    paginator_class = TotalOrderPaginator

    def get_template_names(self):
        if getattr(self.request, "htmx", False):
            htmx_target = self.request.headers.get("HX-Target", "")
            # Toolbar search/filter: return the list content partial
            if htmx_target == "crud-list-content":
                return self.crud_config._get_template_names("list_content")
            # Display area swap (pagination, display switch): return just the display template
            display = self._get_active_display()
            if display and (self.request.GET.get("display") or htmx_target == "crud-display-area"):
                return [display.template_name]
            return self.crud_config._get_template_names("list_partial")
        return self.crud_config._get_template_names("list")

    def get_queryset(self):
        qs = self.crud_config._get_queryset()
        qs = self.crud_config.get_list_queryset(qs, self.request)
        qs = _apply_list_search(qs, self.request, self.crud_config)
        qs = _apply_list_filters(qs, self.request, self.crud_config)
        qs = _apply_admin_filters(qs, self.request, self.crud_config)
        qs = _apply_ordering(qs, self.request, self.crud_config)
        return qs

    def _get_active_display(self):
        """Determine the active display for this request."""
        cfg = self.crud_config
        displays = cfg._get_displays()
        if not displays:
            return None

        # Check ?display= query param
        requested = self.request.GET.get("display", "")
        if requested:
            for d in displays:
                if d.name == requested:
                    return d

        # Default display
        if cfg.default_display:
            d = cfg.default_display
            return d() if isinstance(d, type) else d
        return displays[0]

    def get_context_data(self, **kwargs):
        from .displays import build_palette_context

        context = super().get_context_data(**kwargs)
        cfg = self.crud_config

        # Toolbar context (search + filters). The queryset handed over is
        # scoped by `get_list_queryset` but deliberately NOT narrowed by this
        # request's own filters: the filter choices must stay switchable.
        context.update(
            _build_toolbar_context(
                self.request,
                cfg,
                cfg.get_list_queryset(cfg._get_queryset(), self.request),
            )
        )

        # Empty-state branch selector. The empty state is lower-cased mid-sentence
        # and says what to do next: an empty list *after a search* means "widen
        # it", not "there is nothing here".
        context["has_active_filters"] = _has_active_filters(self.request, cfg)

        # Total count for toolbar (before pagination, after search/filter)
        qs = self.get_queryset()
        context["toolbar_total_count"] = qs.count()

        # List accessories — pass UNFILTERED queryset so stats reflect totals
        if cfg.list_accessories:
            full_qs = cfg._get_queryset()
            full_qs = cfg.get_list_queryset(full_qs, self.request)
            rendered = []
            for accessory in cfg.list_accessories:
                rendered.append(accessory.render(full_qs, cfg, self.request))
            context["list_accessories_html"] = rendered

        # Try display protocol first (when displays are configured)
        display = self._get_active_display()
        if display:
            display_ctx = display.get_context(qs, cfg, self.request)
            context.update(display_ctx)
            if cfg.page_sizes:  # the pager's "Rows per page" (render_paginator reads these)
                context["page_sizes"] = tuple(cfg.page_sizes)
                context["per_page"] = cfg.page_size_for(self.request)
            context["display_template"] = display.template_name
            context["active_display"] = display.name
            all_displays = cfg._get_displays()
            context["display_palette"] = build_palette_context(all_displays, display, self.request)
            if len(all_displays) > 1:
                context["available_displays"] = all_displays
            # Per-display bulk opt-out: displays can set supports_bulk=False
            if not getattr(display, "supports_bulk", True):
                context["enable_bulk"] = False
        else:
            # Legacy basic table path — attach the shared pagination helpers.
            page_obj = context.get("page_obj")
            if page_obj:
                from .pagination import attach_display_helpers

                attach_display_helpers(page_obj)
        return context


class _CRUDDetailBase(_CRUDObjectPermissionMixin, _CRUDContextMixin, DetailView):
    def get_template_names(self):
        if getattr(self.request, "htmx", False):
            display = self._get_active_detail_display()
            if display and self.request.GET.get("display"):
                return [display.template_name]
        return self.crud_config._get_template_names("detail")

    def get_queryset(self):
        # Scoped like the list (get_detail_queryset defaults to get_list_queryset)
        # so a row hidden from the list isn't readable at its own URL.
        return self.crud_config.get_detail_queryset(
            self.crud_config._get_queryset(), self.request
        )

    def _get_active_detail_display(self):
        """Determine the active detail display for this request."""
        cfg = self.crud_config
        displays = cfg._get_detail_displays()
        if not displays:
            return None

        requested = self.request.GET.get("display", "")
        if requested:
            for d in displays:
                if d.name == requested:
                    return d

        if cfg.default_display:
            d = cfg.default_display
            return d() if isinstance(d, type) else d
        return displays[0]

    def get_context_data(self, **kwargs):
        from .displays import build_palette_context

        context = super().get_context_data(**kwargs)
        cfg = self.crud_config

        display = self._get_active_detail_display()
        if display:
            display_ctx = display.get_context(self.object, cfg, self.request)
            context.update(display_ctx)
            context["display_template"] = display.template_name
            context["active_display"] = display.name
            all_displays = cfg._get_detail_displays()
            context["display_palette"] = build_palette_context(all_displays, display, self.request)
            if len(all_displays) > 1:
                context["available_displays"] = all_displays

        # Related tabs: enrich _get_related_tabs() with live counts and URLs
        tabs = cfg._visible_related_tabs(self.request)
        if tabs:
            url_base = cfg._get_url_base()
            related_tabs = []
            for tab in tabs:
                accessor = tab["accessor"]
                related_crud = tab["related_crud"]
                related_url_base = related_crud._get_url_base()
                enriched = {
                    # Identity
                    "accessor": accessor,
                    "field_name": tab["field_name"],
                    # Display
                    "verbose_name": tab["verbose_name"],
                    "verbose_name_singular": str(tab["related_model"]._meta.verbose_name).capitalize(),
                    "count": cfg._related_tab_rows(self.object, tab, self.request).count(),
                    # Related model info (for custom templates)
                    "related_model_name": tab["related_model"]._meta.model_name,
                    "related_app_label": tab["related_model"]._meta.app_label,
                    "related_url_base": related_url_base,
                    "related_list_url": related_crud._reverse(f"{related_url_base}-list"),
                    # Tab content URL (HTMX or full-page)
                    "content_url": cfg._reverse(
                        f"{url_base}-related-tab",
                        kwargs={"pk": self.object.pk, "accessor": accessor},
                    ),
                }
                related_tabs.append(enriched)
            context["related_tabs"] = related_tabs

        return context


class _CRUDFormDisplayMixin:
    """Shared display protocol logic for create and update views."""

    _form_action = "form"  # Override in subclass: "create" or "edit"

    def get_form_kwargs(self):
        """Pass ``user=request.user`` to a form that accepts it — the same rule
        REST, MCP and ``sc`` apply through ``form_bridge.build_form``, so a
        form scoping its own choices per user (or stamping an owner) gets the
        user on every surface without each CRUDView injecting it."""
        from .form_bridge import _accepts_user

        kwargs = super().get_form_kwargs()
        user = getattr(self.request, "user", None)
        if user is not None and _accepts_user(self.get_form_class()):
            kwargs["user"] = user
        return kwargs

    def _get_active_form_display(self):
        """Determine the active form display for this request."""
        cfg = self.crud_config
        displays = cfg._get_form_displays(self._form_action)
        if not displays:
            return None

        requested = self.request.GET.get("display", "")
        if requested:
            for d in displays:
                if d.name == requested:
                    return d

        if cfg.default_form_display:
            d = cfg.default_form_display
            return d() if isinstance(d, type) else d
        return displays[0]

    def _inject_display_context(self, context, obj=None):
        """Add display protocol context if form displays are configured."""
        from .displays import build_palette_context

        display = self._get_active_form_display()
        if display:
            display_ctx = display.get_context(context.get("form"), obj, self.crud_config, self.request)
            context.update(display_ctx)
            context["display_template"] = display.template_name
            context["active_display"] = display.name
            all_displays = self.crud_config._get_form_displays(self._form_action)
            context["display_palette"] = build_palette_context(all_displays, display, self.request)
            if len(all_displays) > 1:
                context["available_displays"] = all_displays
        return context


class _CRUDCreateBase(_CRUDFormDisplayMixin, _CRUDContextMixin, CreateView):
    _form_action = "create"
    _model_permission = "add"

    def get_template_names(self):
        if getattr(self.request, "htmx", False):
            display = self._get_active_form_display()
            if display and self.request.GET.get("display"):
                return [display.template_name]
        return self.crud_config._get_template_names("create")

    def get_form_class(self):
        return self.crud_config.form_class or self.crud_config._make_form_class()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return self._inject_display_context(context, obj=None)

    def form_valid(self, form):
        # The documented `on_form_valid` hook fired from REST, MCP and bulk
        # update but NOT from the primary (web) path, so every CRUDView using it
        # to stamp an owner / denormalise / file an approval had a data-integrity
        # hole reachable from the UI.
        response = super().form_valid(form)
        self.crud_config.on_form_valid(self.request, form, self.object, is_create=True)
        _audit_web_write(self.request, self.object, ADDITION, _change_message(form, add=True))
        return response

    def get_success_url(self):
        return self.crud_config._reverse(f"{self.crud_config._get_url_base()}-list")


#: The edit form's hidden input carrying the row version it was opened at.
ROW_VERSION_INPUT = "_row_version"  # row_versions.FORM_INPUT


def add_stale_version_error(form, request, exc) -> None:
    """Say on ``form`` that the row moved on since the page was opened
    (``exc`` a ``row_versions.VersionMismatch``), with the way to reload it.
    For an edit view that saves on its own path rather than ``form_valid``."""
    from .row_versions import stale_message

    form.add_error(None, stale_message(request, exc))


class _CRUDUpdateBase(_CRUDObjectPermissionMixin, _CRUDFormDisplayMixin, _CRUDContextMixin, UpdateView):
    _form_action = "edit"
    _model_permission = "change"

    def get_template_names(self):
        if getattr(self.request, "htmx", False):
            display = self._get_active_form_display()
            if display and self.request.GET.get("display"):
                return [display.template_name]
        return self.crud_config._get_template_names("edit")

    def get_queryset(self):
        return self.crud_config.get_detail_queryset(
            self.crud_config._get_queryset(), self.request
        )

    def get_form_class(self):
        return self.crud_config.form_class or self.crud_config._make_form_class()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The version this page was opened at, posted back as _row_version so a
        # save doesn't overwrite a change made meanwhile (row_versions.py). A
        # re-shown form keeps the version first read, not the one now stored.
        posted = self.request.POST.get(ROW_VERSION_INPUT, "") if self.request.method == "POST" else ""
        context["row_version"] = posted or self.row_version(context.get("form"))
        context["row_version_input"] = ROW_VERSION_INPUT
        return self._inject_display_context(context, obj=self.object)

    def row_version(self, form=None, *, lock=False) -> str:
        """The version this page carries (row_versions.page_version): the row's
        columns and the many-to-many fields its form shows or saves, not the
        others (an account's page doesn't edit its groups; G5-2). A page that
        saves another row too (the User Manager: the profile) adds it here."""
        from . import row_versions

        return row_versions.page_version(self.object, form or self.get_form_class(), lock=lock)

    def form_valid(self, form):
        from django.db import transaction

        from . import row_versions

        expected = self.request.POST.get(ROW_VERSION_INPUT) or None
        if expected is None:  # a template of its own without the hidden input
            return self._save(form)
        with transaction.atomic():
            try:
                row_versions.compare(self.row_version(form, lock=True), expected)
            except row_versions.VersionMismatch as exc:
                add_stale_version_error(form, self.request, exc)
                return self.form_invalid(form)
            return self._save(form)

    def form_invalid(self, form):
        # The header, title and breadcrumb name the row as stored, not the
        # values just refused (ModelForm validation wrote them onto it; G2-3).
        from .row_versions import stored_copy

        self.object = stored_copy(self.object)
        return super().form_invalid(form)

    def _save(self, form):
        from django.core.exceptions import ValidationError
        from django.utils.html import format_html

        from .exceptions import Conflict

        # See _CRUDCreateBase.form_valid — same gap on the edit path.
        try:
            response = super().form_valid(form)
        except ValidationError as exc:
            # The model refused at save time (something it checks changed after the
            # form was valid): the form again with why, never a 500 (Q4-1).
            for message in exc.messages:
                form.add_error(None, message)
            return self.form_invalid(form)
        except Conflict as exc:
            # Changed since the page was opened (Y1-2): the form again, saying so,
            # with a way to the current version — never a 500.
            reload_link = format_html(
                '<span class="stale-version">{} <a class="stale-version-reload" href="{}">Reload this page</a> '
                "to see it as it is now (copy anything you typed first).</span>",
                str(exc),
                self.request.path,
            )
            form.add_error(None, reload_link)
            return self.form_invalid(form)
        self.crud_config.on_form_valid(self.request, form, self.object, is_create=False)
        _audit_web_write(self.request, self.object, CHANGE, _change_message(form, add=False))
        return response

    def get_success_url(self):
        # Redirect to the detail page when the view exposes DETAIL; otherwise
        # fall back to the list (a DETAIL-less CRUDView has no `-detail` route,
        # so reversing it would 500 after a successful save).
        cfg = self.crud_config
        base = cfg._get_url_base()
        if Action.DETAIL in cfg.actions:
            return cfg._reverse(f"{base}-detail", kwargs={"pk": self.object.pk})
        return cfg._reverse(f"{base}-list")


class _CRUDDeleteBase(_CRUDObjectPermissionMixin, _CRUDContextMixin, DeleteView):
    _model_permission = "delete"

    def get_template_names(self):
        return self.crud_config._get_template_names("confirm_delete")

    def get_queryset(self):
        return self.crud_config.get_detail_queryset(
            self.crud_config._get_queryset(), self.request
        )

    def _deletion_summary(self):
        """What else goes with this row, from Django's own deletion collector,
        so "Are you sure?" says what the reader is agreeing to. Staff see the
        cascaded rows by name; anyone else sees counts, since a row's children
        aren't always rows its owner may read. ``None`` if it can't be worked out."""
        from .deletion import summarize_deletion

        user = getattr(self.request, "user", None)
        try:
            return summarize_deletion(
                self.object,
                user=user if self.crud_config.uses_model_permissions() else None,
                names=bool(getattr(user, "is_staff", False)),
            )
        except Exception:
            logger.exception(
                "Could not list what deleting %s pk=%s would remove", type(self.object).__name__, self.object.pk
            )
            return None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["deletion"] = self._deletion_summary()
        return context

    def get(self, request, *args, **kwargs):
        # The list and detail pages confirm in a modal; it asks for just the
        # summary, rendered by the same include the full page uses.
        if request.headers.get("X-SmallStack-Delete-Summary"):
            from django.template.loader import render_to_string

            self.object = self.get_object()
            deletion = self._deletion_summary()
            html = render_to_string(
                "smallstack/crud/includes/delete_summary.html", {"deletion": deletion}, request=request
            )
            response = HttpResponse(html)
            if deletion is not None and deletion.blocked:
                response["X-SmallStack-Delete-Blocked"] = "1"
            return response
        return super().get(request, *args, **kwargs)

    def get_success_url(self):
        return self.crud_config._reverse(f"{self.crud_config._get_url_base()}-list")

    def form_valid(self, form):
        # on_delete runs in the delete's transaction on every surface (here,
        # REST, REST bulk, MCP) — a failed delete rolls its side effects back.
        # The audit row is written in the same transaction, before the delete
        # clears obj.pk, so a refused delete leaves no entry behind.
        self.crud_config.check_cascade_permission(self.object, self.request)
        with transaction.atomic():
            self.crud_config.on_delete(self.request, self.object)
            _audit_web_write(self.request, self.object, DELETION)
            return super().form_valid(form)

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except PermissionDenied as e:
            msg = str(e) or "You don't have permission to delete this."
            if getattr(request, "htmx", False) or request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return HttpResponse(msg, status=403)
            raise
        except (ProtectedError, RestrictedError) as e:
            protected = getattr(e, "protected_objects", None) or getattr(e, "restricted_objects", set())
            model_name = type(next(iter(protected))).__name__ if protected else "other records"
            count = len(protected)
            msg = f"Cannot delete — {count} {model_name} record{'s' if count != 1 else ''} still linked."
        except IntegrityError:
            msg = "Cannot delete — a database constraint prevented this action."
        except Exception:
            logger.exception("Delete of %s pk=%s failed", self.crud_config.model.__name__, kwargs.get("pk"))
            msg = "Delete failed — an unexpected error occurred."
        else:
            return  # unreachable, but keeps linters happy
        if getattr(request, "htmx", False) or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return HttpResponse(msg, status=409)
        messages.error(request, msg)
        return _redirect(self.get_success_url())


def _log_bulk_action(request, verb: str, model: type[Model], ok_ids: list, errors: dict, *, fields=None) -> None:
    """One structured log line per bulk action — the log-viewer-visibility half of the fix.

    Deliberately ONE line, not one per row: a bulk delete/update can touch
    thousands of rows, and a `LogRecord` per row would be the "unbounded
    growth under load" failure mode `DatabaseLogHandler` itself exists to
    avoid (see its module docstring). The row count and error count are
    always exact in the message text; the row IDs in `extra` are capped
    (`_BULK_LOG_ID_CAP`) so one huge bulk action can't blow up a single log
    line/row — this is a "was there activity, and roughly what" record, not a
    substitute for the per-object audit trail `_audit_bulk_action` writes.
    """
    actor = request.user.get_username() if getattr(request.user, "is_authenticated", False) else "anonymous"
    extra = {"ids": ok_ids[:_BULK_LOG_ID_CAP], "errors": errors}
    if fields is not None:
        extra["fields"] = fields
    # Deletes log at WARNING so they reach the DB log handler at its default
    # WARNING baseline — at INFO the "visible in the log viewer" half of the
    # v0.20.0 fix never persisted. Updates stay INFO.
    logger.log(
        logging.WARNING if verb == "delete" else logging.INFO,
        "Bulk %s: %s %s %d/%d %s row(s), %d error(s)",
        verb,
        actor,
        "deleted" if verb == "delete" else "updated",
        len(ok_ids),
        len(ok_ids) + len(errors),
        model.__name__,
        len(errors),
        extra=extra,
    )


def _audit_bulk_action(
    request, model: type[Model], snapshots: list[tuple[Any, str]], action_flag: int, message: str
) -> None:
    """Per-object audit trail entries for a bulk action, written in one query.

    Takes ``(pk, repr)`` snapshots rather than live model instances — for
    delete specifically, ``obj.pk`` is set to ``None`` by Django the moment
    ``obj.delete()`` succeeds, so building the entries from the
    already-deleted instances afterward (as Django admin's own
    ``LogEntry.objects.log_actions()`` batch helper does, by reading
    ``obj.pk`` itself) would silently write every row with ``object_id=None``.
    Capturing ``(pk, str(obj))`` *before* deleting sidesteps that; using the
    same snapshot shape for bulk update too (where the object survives) keeps
    one code path for both instead of two.

    Still one ``bulk_create`` query for however many rows were touched — the
    same "who touched exactly which record" answerability a single-object
    write gets via `AuditMixin`, without paying N queries for it. Best-effort
    and silent on failure — audit logging must never be why a bulk action
    itself fails — and skipped entirely for an unauthenticated actor, since
    `LogEntry.user` is required.
    """
    if not snapshots or getattr(request.user, "pk", None) is None:
        return
    try:
        from django.contrib.contenttypes.models import ContentType

        ct = ContentType.objects.get_for_model(model)
        entries = [
            LogEntry(
                user_id=request.user.pk,
                content_type_id=ct.pk,
                object_id=str(pk),
                object_repr=repr_str,
                action_flag=action_flag,
                change_message=message,
            )
            for pk, repr_str in snapshots
        ]
        LogEntry.objects.bulk_create(entries)
    except Exception:
        logger.exception("Bulk action audit trail write failed for %s", model.__name__)


class _CRUDBulkActionView:
    """Handles bulk delete and bulk update operations via POST.

    Processes objects individually to respect per-object permission hooks
    and catch ProtectedError per row.
    """

    crud_config: type["CRUDView"]  # injected by CRUDView._make_bulk_action_view()

    @classmethod
    def as_view(cls):
        from django.views import View

        config = cls.crud_config

        class BulkView(View):
            def post(self, request, *args, **kwargs):
                import json as _json

                # Parse request body (JSON or form data)
                content_type = request.content_type or ""
                if "json" in content_type:
                    try:
                        body = _json.loads(request.body)
                    except (ValueError, _json.JSONDecodeError):
                        return HttpResponse(
                            _json.dumps({"error": "Invalid JSON"}),
                            status=400,
                            content_type="application/json",
                        )
                    action = body.get("action", "")
                    ids = body.get("ids", [])
                    fields_data = body.get("fields", {})
                else:
                    action = request.POST.get("action", "")
                    ids = request.POST.getlist("ids[]") or request.POST.getlist("ids")
                    fields_data = {}

                # Validate IDs
                try:
                    ids = config._coerce_pks(ids)  # pk-type aware, not int-only
                except (ValueError, TypeError, DjangoValidationError):
                    return HttpResponse(
                        _json.dumps({"error": "Invalid IDs"}),
                        status=400,
                        content_type="application/json",
                    )

                if not ids:
                    return HttpResponse(
                        _json.dumps({"error": "No IDs provided"}),
                        status=400,
                        content_type="application/json",
                    )

                needed = {"delete": "delete", "update": "change"}.get(action)
                if needed and not config.has_model_permission(request, needed):
                    return HttpResponse(
                        _json.dumps({"error": f"You need the {needed} permission for this."}),
                        status=403,
                        content_type="application/json",
                    )

                if action == "delete":
                    return self._bulk_delete(request, ids, config)
                elif action == "update":
                    return self._bulk_update(request, ids, fields_data, config)
                else:
                    return HttpResponse(
                        _json.dumps({"error": f"Unknown action: {action}"}),
                        status=400,
                        content_type="application/json",
                    )

            def _bulk_delete(self, request, ids, cfg):
                import json as _json

                # A view that doesn't offer the single action (a read-only
                # one) never takes it in bulk either.
                if BulkAction.DELETE not in cfg.bulk_actions or Action.DELETE not in cfg.actions:
                    return HttpResponse(
                        _json.dumps({"error": "Bulk delete not enabled"}),
                        status=403,
                        content_type="application/json",
                    )

                qs = cfg.get_detail_queryset(cfg._get_queryset(), request).filter(pk__in=ids)
                objects = {obj.pk: obj for obj in qs}
                deleted_ids = []
                deleted_snapshots = []  # (pk, repr) captured before delete() clears obj.pk
                errors = {}

                for pk in ids:
                    obj = objects.get(pk)
                    if obj is None:
                        errors[str(pk)] = "Not found"
                        continue
                    if not cfg.can_delete(obj, request):
                        errors[str(pk)] = "Permission denied"
                        continue
                    # The per-object hook must run here too: a bulk action is a
                    # write to N single objects, and a view that expresses
                    # ownership in check_object_permission (rather than in
                    # get_detail_queryset) would otherwise have it bypassed by
                    # the least-travelled route.
                    try:
                        cfg.check_object_permission(obj, request)
                        cfg.check_cascade_permission(obj, request)
                    except (PermissionDenied, Http404):
                        errors[str(pk)] = "Permission denied"
                        continue
                    try:
                        # Captured before delete(): Django sets obj.pk to None
                        # the moment the delete succeeds, so this must not be
                        # read back off the object afterward.
                        object_repr = str(obj)[:200]
                        with transaction.atomic():
                            cfg.on_delete(request, obj)
                            obj.delete()
                        deleted_ids.append(pk)
                        deleted_snapshots.append((pk, object_repr))
                    except (ProtectedError, RestrictedError) as e:
                        protected = getattr(e, "protected_objects", None) or getattr(e, "restricted_objects", set())
                        name = type(next(iter(protected))).__name__ if protected else "other records"
                        cnt = len(protected)
                        s = "s" if cnt != 1 else ""
                        errors[str(pk)] = f"Cannot delete — {cnt} {name} record{s} still linked."
                    except IntegrityError:
                        errors[str(pk)] = "Cannot delete — a database constraint prevented this action."
                    except Exception:
                        logger.exception("Bulk delete of %s pk=%s failed", cfg.model.__name__, pk)
                        errors[str(pk)] = "Delete failed — an unexpected error occurred."

                msg = f"Deleted {len(deleted_ids)} of {len(ids)}"
                _log_bulk_action(request, "delete", cfg.model, deleted_ids, errors)
                _audit_bulk_action(request, cfg.model, deleted_snapshots, DELETION, "Bulk delete via CRUDView")

                return HttpResponse(
                    _json.dumps({"deleted": deleted_ids, "errors": errors, "message": msg}),
                    content_type="application/json",
                )

            def _bulk_update(self, request, ids, fields_data, cfg):
                import json as _json

                # A view that doesn't offer the single action (a read-only
                # one) never takes it in bulk either.
                if BulkAction.UPDATE not in cfg.bulk_actions or Action.UPDATE not in cfg.actions:
                    return HttpResponse(
                        _json.dumps({"error": "Bulk update not enabled"}),
                        status=403,
                        content_type="application/json",
                    )

                if not fields_data:
                    return HttpResponse(
                        _json.dumps({"error": "No fields provided"}),
                        status=400,
                        content_type="application/json",
                    )

                # Validate field names
                allowed = set(cfg.can_bulk_update_fields())
                invalid = set(fields_data.keys()) - allowed
                if invalid:
                    return HttpResponse(
                        _json.dumps({"error": f"Fields not allowed for bulk update: {', '.join(sorted(invalid))}"}),
                        status=400,
                        content_type="application/json",
                    )

                qs = cfg.get_detail_queryset(cfg._get_queryset(), request).filter(pk__in=ids)
                objects = {obj.pk: obj for obj in qs}
                updated = []
                updated_snapshots = []  # (pk, repr) captured just after form.save()
                errors = {}

                for pk in ids:
                    obj = objects.get(pk)
                    if obj is None:
                        errors[str(pk)] = "Not found"
                        continue
                    if not cfg.can_update(obj, request):
                        errors[str(pk)] = "Permission denied"
                        continue
                    try:
                        cfg.check_object_permission(obj, request)  # see _bulk_delete
                    except (PermissionDenied, Http404):
                        errors[str(pk)] = "Permission denied"
                        continue

                    # Build PATCH-style form: merge existing values with new fields
                    from .form_bridge import merge_form_payload

                    form_class = cfg.form_class or cfg._make_form_class()
                    merged = merge_form_payload(
                        form_class,
                        fields_data,
                        instance=obj,
                        instance_fields=cfg.fields or [],
                    )
                    form = form_class(merged, instance=obj)
                    if form.is_valid():
                        obj = form.save()
                        cfg.on_form_valid(request, form, obj, is_create=False)
                        updated.append(pk)
                        updated_snapshots.append((obj.pk, str(obj)[:200]))
                    else:
                        errors[str(pk)] = {k: [str(e) for e in v] for k, v in form.errors.items()}

                total = len(ids)
                updated_count = len(updated)
                msg = f"Updated {updated_count} of {total}"
                _log_bulk_action(request, "update", cfg.model, updated, errors, fields=sorted(fields_data))
                _audit_bulk_action(
                    request,
                    cfg.model,
                    updated_snapshots,
                    CHANGE,
                    f"Bulk update via CRUDView (fields: {', '.join(sorted(fields_data))})",
                )

                return HttpResponse(
                    _json.dumps({"updated": updated, "errors": errors, "message": msg}),
                    content_type="application/json",
                )

        # Apply mixins
        bases = tuple(config._resolved_mixins()) + (BulkView,)
        view_cls = type(f"{config.model.__name__}BulkActionView", bases, {})
        return view_cls.as_view()


def _make_bulk_update_form_view(crud_config):
    """Create a view that returns HTML for the bulk update field picker."""
    from django.views import View

    config = crud_config

    class BulkUpdateFormView(View):
        def get(self, request, *args, **kwargs):
            from django.utils.html import escape

            if not config.has_model_permission(request, "change"):
                raise Refusal("You need the change permission for this.")

            allowed_fields = config.can_bulk_update_fields()
            form_class = config.form_class or config._make_form_class()
            form = form_class()

            html_parts = []
            for field_name in allowed_fields:
                if field_name not in form.fields:
                    continue
                field = form.fields[field_name]
                label = field.label or field_name.replace("_", " ").capitalize()
                attrs = {
                    "id": f"id_bulk_{field_name}",
                    "class": "vTextField",
                    "style": "width: 100%;",
                }
                widget_html = field.widget.render(
                    f"bulk_{field_name}",
                    None,
                    attrs=attrs,
                )

                esc_name = escape(field_name)
                esc_label = escape(label)
                html_parts.append(
                    '<div class="bulk-field-row">'
                    '<label class="bulk-field-label">'
                    f'<input type="checkbox" class="bulk-field-toggle"'
                    f' data-field="{esc_name}">'
                    f" {esc_label}"
                    "</label>"
                    '<div class="bulk-field-widget"'
                    ' style="display: none; margin-top: 0.5rem;">'
                    f"{widget_html}"
                    "</div>"
                    "</div>"
                )

            # The field toggles' behaviour lives in bulk_update_modal.js (a delegated
            # listener). A <script> here never ran: the modal inserts this
            # fragment with innerHTML, which doesn't execute scripts.

            return HttpResponse("".join(html_parts))

    # Apply mixins
    bases = tuple(config._resolved_mixins()) + (BulkUpdateFormView,)
    view_cls = type(f"{config.model.__name__}BulkUpdateFormView", bases, {})
    return view_cls.as_view()


class _CRUDFieldPreviewBase(_CRUDObjectPermissionMixin, _CRUDContextMixin, DetailView):
    """Server-rendered field preview partial, loaded via HTMX."""

    def get_queryset(self):
        return self.crud_config.get_detail_queryset(
            self.crud_config._get_queryset(), self.request
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        field_name = self.kwargs["field_name"]

        # Security: only allow fields whose transform has has_expanded=True
        effective = self.crud_config._get_effective_transforms()
        spec = effective.get(field_name)
        transform, options = _resolve_transform_spec(spec) if spec else (None, {})

        if not transform or not getattr(transform, "has_expanded", False):
            raise Http404

        raw_value = getattr(self.object, field_name, "")
        expanded_ctx = transform.expanded(raw_value, self.object, field_name, ctx, **options)

        ctx["field_name"] = field_name
        ctx.update(expanded_ctx)
        return ctx

    def get_template_names(self):
        field_name = self.kwargs.get("field_name", "")
        effective = self.crud_config._get_effective_transforms()
        spec = effective.get(field_name)
        transform, _ = _resolve_transform_spec(spec) if spec else (None, {})

        if transform and hasattr(transform, "get_expanded_template"):
            custom = transform.get_expanded_template()
            if custom:
                return [custom]

        return self.crud_config._get_template_names("field_preview")


class _CRUDHistoryBase(_CRUDObjectPermissionMixin, _CRUDContextMixin, DetailView):
    """One row's audit trail: every ``LogEntry`` written for it, newest first.

    The same entries Django admin's history page shows, from every surface that
    writes them (these pages, bulk actions, REST, MCP, ``sc``, Django admin).
    """

    history_paginate_by = 25

    def get_template_names(self) -> list[str]:
        return self.crud_config._get_template_names("history")

    def get_queryset(self) -> Any:
        return self.crud_config.get_detail_queryset(self.crud_config._get_queryset(), self.request)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        from django.contrib.contenttypes.models import ContentType

        from .pagination import paginate_queryset

        context = super().get_context_data(**kwargs)
        cfg = self.crud_config
        # Both content types for a proxy model: log_action() records the
        # concrete model, Django admin records the proxy.
        content_types = {
            ContentType.objects.get_for_model(cfg._model(), for_concrete_model=concrete) for concrete in (True, False)
        }
        entries = (
            LogEntry.objects.filter(content_type__in=content_types, object_id=str(self.object.pk))
            .select_related("user")
            .order_by("-action_time", "-pk")
        )
        page_obj = paginate_queryset(entries, self.request, page_size=self.history_paginate_by)
        context.update(
            {
                "history_entries": page_obj.object_list,
                "page_obj": page_obj,
                "detail_url": cfg._reverse(f"{cfg._get_url_base()}-detail", kwargs={"pk": self.object.pk}),
                "detail_url_name": f"{cfg.namespace}:{cfg._get_url_base()}-detail"
                if cfg.namespace
                else f"{cfg._get_url_base()}-detail",
            }
        )
        return context


class _CRUDRelatedTabBase(_CRUDObjectPermissionMixin, _CRUDContextMixin, DetailView):
    """HTMX partial: renders a paginated table of related objects for one tab."""

    def get_queryset(self) -> Any:
        return self.crud_config.get_detail_queryset(
            self.crud_config._get_queryset(), self.request
        )

    def get_template_names(self) -> list[str]:
        """Instance → app → default chain, like every sibling view.

        This alone hardcoded its template, so a project could override every
        other CRUD surface per model but not the related-tab partial — an
        inconsistency rather than a decision (`_CRUDFieldPreviewBase`, directly
        above, resolves the same way).

        The shipped partial lives at ``crud/includes/related_tab_content.html``,
        which does not fit ``_get_template_names``'s ``crud/object_{suffix}``
        default, so it is appended as the final fallback instead of being moved:
        the loader takes the first template that exists, so behavior is
        unchanged when no override is present.
        """
        return [
            *self.crud_config._get_template_names("related_tab"),
            "smallstack/crud/includes/related_tab_content.html",
        ]

    def get(self, request, *args, **kwargs) -> HttpResponse:
        self.object = self.get_object()
        accessor = self.kwargs["accessor"]

        # Validate accessor against allowed tabs
        cfg = self.crud_config
        tabs = cfg._visible_related_tabs(request)
        tab = None
        for t in tabs:
            if t["accessor"] == accessor:
                tab = t
                break
        if tab is None:
            raise Http404

        # The related rows, scoped as the related view scopes them for this user
        related_qs = cfg._related_tab_rows(self.object, tab, request)

        # Related model's CRUDView for field/link config
        related_crud = tab["related_crud"]
        list_fields = list(related_crud._get_list_columns())
        link_field = related_crud._get_link_field()
        url_base = related_crud._get_url_base()

        # Remove FK field pointing back to parent (redundant in context)
        fk_field = tab["field_name"]
        if fk_field and fk_field in list_fields:
            list_fields.remove(fk_field)
            if link_field == fk_field:
                link_field = list_fields[0] if list_fields else None

        # Paginate
        from .pagination import paginate_queryset

        page_obj = paginate_queryset(
            related_qs, request, page_size=cfg.related_tabs_paginate_by
        )

        # Row-link intent for {% crud_table %}, and ONLY that: exactly one action
        # is forwarded, so a related tab renders clickable rows without growing
        # an Edit/Delete action column.
        #
        # This was hardcoded to [Action.DETAIL], so crud_table reversed
        # "<url_base>-detail" for views whose `actions` omit DETAIL — those routes
        # are never generated (see get_urls), giving NoReverseMatch → 500. Because
        # the tab loads lazily over HTMX, that surfaced as a tab with a count badge
        # and an empty body rather than a visible error.
        #
        # Preferring DETAIL then UPDATE matches crud_table's own documented
        # fallback ("no DETAIL ⇒ link the row to the edit view"); with neither, rows
        # render unlinked rather than erroring. Slicing to one keeps a tab whose
        # target routes BOTH from gaining an Edit column it never had. DELETE is
        # never forwarded — a related tab must not become a destructive surface.
        related_actions = list(getattr(related_crud, "actions", None) or [])
        tab_actions = [a for a in (Action.DETAIL, Action.UPDATE) if a in related_actions][:1]

        related_model = tab["related_model"]
        content_url = cfg._reverse(
            f"{cfg._get_url_base()}-related-tab",
            kwargs={"pk": self.object.pk, "accessor": accessor},
        )

        context = self.get_context_data(object=self.object)
        context.update(
            {
                # Table rendering (consumed by {% crud_table %})
                "object_list": page_obj.object_list,
                "page_obj": page_obj,
                "list_fields": list_fields,
                "link_field": link_field,
                "url_base": url_base,
                "url_namespace": related_crud.namespace,
                "crud_actions": tab_actions,
                # The rows in this tab belong to the RELATED model, so the table
                # must be rendered through the related view's config. _CRUDContextMixin
                # seeded this with the PARENT's config, and {% crud_table %} reads
                # row_link_url(), row_actions() and column_widths off it — so parent
                # hooks were applied to child rows, silently pointing a row at an
                # unrelated record that merely shared its pk.
                "crud_config": related_crud,
                "field_transforms": related_crud._get_effective_transforms(),
                "enable_bulk": False,
                # Related tab metadata (for custom templates)
                "related_tab_accessor": accessor,
                "related_tab_field_name": fk_field,
                "related_tab_verbose_name": str(related_model._meta.verbose_name_plural).capitalize(),
                "related_tab_verbose_name_singular": str(related_model._meta.verbose_name).capitalize(),
                "related_tab_model_name": related_model._meta.model_name,
                "related_tab_app_label": related_model._meta.app_label,
                "related_tab_content_url": content_url,
                "related_tab_list_url": related_crud._reverse(f"{url_base}-list"),
                "related_tab_total_count": page_obj.paginator.count,
            }
        )
        return self.render_to_response(context)


# ---------------------------------------------------------------------------
# Transform spec resolution
# ---------------------------------------------------------------------------


def _resolve_transform_spec(spec) -> tuple[Any, dict]:
    """Resolve a field_transforms value to (transform_or_callable, options_dict).

    Spec formats:
        "preview"                → (PreviewTransform instance, {})
        ("badge", {"colors":…})  → (BadgeTransform instance, {"colors":…})
        callable                 → (callable, {})
    """
    if callable(spec) and not isinstance(spec, str):
        return spec, {}
    if isinstance(spec, str):
        transform = _transforms.get(spec)
        return transform, {}
    if isinstance(spec, (tuple, list)) and len(spec) == 2:
        name, options = spec
        transform = _transforms.get(name)
        return transform, options if isinstance(options, dict) else {}
    return None, {}


# ---------------------------------------------------------------------------
# CRUDView configuration class
# ---------------------------------------------------------------------------


# The CRUDView attributes of the removed one-flag model feed. Declaring any of
# them raises ImproperlyConfigured in CRUDView.__init_subclass__ (see there).
_REMOVED_RSS_ATTRS: tuple[str, ...] = (
    "enable_rss",
    "rss_slug",
    "rss_title_field",
    "rss_description_field",
    "rss_date_field",
    "rss_author_field",
    "rss_ordering",
    "rss_access",
    "rss_limit",
    "rss_feed_title",
    "rss_feed_description",
    "rss_item_extra",
)


#: Which action each generated view serves — what ``CRUDView.view_mixins``
#: is keyed by. The field-preview and related-tab helpers take none.
_BASE_ACTIONS: dict[type, Action] = {
    _CRUDListBase: Action.LIST,
    _CRUDCreateBase: Action.CREATE,
    _CRUDDetailBase: Action.DETAIL,
    _CRUDUpdateBase: Action.UPDATE,
    _CRUDDeleteBase: Action.DELETE,
}


class CRUDView:
    """Configuration class that generates CRUD views and URL patterns.

    Config source:
        admin_class:      ModelAdmin subclass for config (list_display, search_fields, etc.)
                          When set, CRUDView reads field/layout config from it.
                          When not set, falls back to explicit class attributes (backward compat).

    Model/data:
        model:            Django model class (required)
        fields:           Form fields for create/update (required unless admin_class provides them)
        list_fields:      Columns shown in list table (defaults to admin_class.list_display or fields)
        detail_fields:    Fields shown in detail view (defaults to fields)
        link_field:       Which column links to detail (defaults to first list_field)

    View/routing (not from ModelAdmin):
        url_base:         URL prefix, e.g. "manage/users" (defaults to model_name)
        paginate_by:      Items per page (defaults to admin_class.list_per_page or None)
        mixins:           Auth mixins applied to all generated views
        view_mixins:      {Action: [mixin, ...]} — ordinary Django view mixins
                          added to one action's generated view (see below)
        actions:          Which CRUD actions to generate (default: all 5)
        breadcrumb_parent: Optional (label, url_name) for parent breadcrumb

    Display:
        displays:         Available display classes (empty = legacy auto-detect)
        default_display:  Initial display (defaults to first in displays)
        detail_displays:  Display classes for detail view

    Customising a generated view: put the override in a mixin and list it
    under its action. It sits ahead of the generated base in the MRO, so
    ``super()`` reaches the framework's behaviour::

        class ReportDeleteMixin:
            def get_context_data(self, **kwargs):
                context = super().get_context_data(**kwargs)
                context["columns"] = self.object.periods
                return context

        class ReportCRUDView(CRUDView):
            view_mixins = {Action.DELETE: [ReportDeleteMixin]}

    Prefer the classmethod hooks (``get_list_queryset``, ``can_update``,
    ``on_form_valid``, ``on_delete``, ``row_actions``…) when one fits: those
    apply to REST and MCP too, a view mixin only to the HTML view. So a view
    mixin that refuses someone (a permission, staff or login check, its own
    ``test_func`` or ``dispatch``) makes every other surface refuse the whole
    view (``smallstack.W003``) until the view overrides
    ``has_model_permission(request, action)`` to say the same per action.

    Legacy:
        form_class:       Custom ModelForm (auto-generated if None)
        queryset:         Custom queryset (model.objects.all() if None)
        field_formatters: Deprecated — use field_transforms
        preview_fields:   Deprecated — use field_transforms
        field_transforms: {field_name: "transform_name" | ("name", {opts}) | callable}
    """

    # Model→CRUDView registry: populated eagerly via __init_subclass__ so
    # apps.mcp.AppConfig.ready() can iterate before URL config runs.
    # get_urls() still tops it up — that path remains for legacy compatibility.
    #
    # First-wins (setdefault) on both write paths: the user's CRUDView is
    # defined when its module is imported by Django's app loader. Any
    # CRUDView subclass defined later — notably the Explorer<Model>CRUDView
    # classes apps.explorer dynamically synthesises in its AppConfig.ready()
    # — must not overwrite it. Overwriting silently displaces the user's
    # class from any code that walks _registry at runtime (mcp_doctor's
    # orphan detector, related-tabs URL resolution, etc.), pointing them at
    # Explorer's clone instead.
    _registry: dict[type[Model], type["CRUDView"]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        stale = [name for name in _REMOVED_RSS_ATTRS if name in cls.__dict__]
        if stale:
            raise ImproperlyConfigured(
                f"{cls.__module__}.{cls.__name__} declares {', '.join(stale)}: the one-flag "
                "model feed (enable_rss) was removed in SmallStack 0.25.1 because it published "
                "model.objects.all() with no tenancy or visibility hook. Publish a curated "
                "apps.feeds.Feed over your own scoped queryset and register_feed() it — "
                "see UPGRADING.md (v0.25.1) and docs/skills/rss.md for the 10-line migration."
            )
        model = getattr(cls, "model", None)
        if model is not None:
            CRUDView._registry.setdefault(model, cls)

    # Config source
    admin_class: Any = None  # ModelAdmin subclass — the standard Django config DSL

    # Model/data. These are `None`-defaulted config slots that subclasses
    # override with concrete values; the explicit Optional annotations let the
    # type checker accept those overrides (a bare `= None` infers type `None`).
    model: type[Any] | None = None
    fields: list[str] | None = None
    list_fields: list[str] | None = None
    # UI-only override: narrower column set for list template. API/CSV still use list_fields.
    list_columns: list[str] | None = None
    detail_fields: list[str] | None = None
    link_field: str | None = None

    # View/routing
    url_base: str | None = None
    namespace: str | None = None  # URL namespace for child ExplorerSite instances
    paginate_by = 25
    # Opt-in "Rows per page" choice on the HTML list, e.g. PAGE_SIZE_CHOICES
    # (apps.smallstack.pagination). When set, ``?per_page=`` picks one of these
    # (anything else falls back to the first, which replaces paginate_by as the
    # default) and the list's pager shows the control. Empty = paginate_by, fixed.
    page_sizes: tuple[int, ...] = ()
    # Auth mixins wrapped around every generated view (HTML + REST). SECURE BY
    # DEFAULT: leave `mixins` unset (None) and the framework applies
    # LoginRequiredMixin. Set it explicitly to override entirely
    # (e.g. [StaffRequiredMixin], or [] for a fully public view). To make a view
    # anonymous, prefer the readable `public = True` flag below. Resolved via
    # `_resolved_mixins()`.
    mixins: list[Any] | None = None
    public = False  # opt into anonymous access (only when `mixins` is unset)
    # Django model permissions, opt-in. When True, every surface (these pages,
    # REST, MCP, `sc --user`) also requires the user's view / add / change /
    # delete permission on the model, as Django admin does; superusers hold all
    # four. It adds to `mixins`, it doesn't replace them. Off by default because
    # a member-facing view's users usually hold no model permissions at all.
    model_permissions = False
    # A gate beyond `mixins` that every surface checks: these pages, REST, MCP,
    # search and `sc --user`. A permission ("calls.view_client_financials"), a
    # list of them (all needed), or a callable(request) -> bool. Declare it
    # whenever a mixin narrows access past staff or login: REST, MCP and search
    # don't run mixins, so without it they would serve what the page refuses
    # (and they refuse a view whose mixin they can't evaluate; see
    # `unevaluated_mixins`). Search and `sc` pass a request that carries only
    # `.user`, so a callable must not rely on anything else. Superusers pass a
    # permission string, as with every `has_perm`.
    required_permission: PermissionGate | None = None
    # A "History" page per row (`<pk>/history/`) listing its LogEntry audit
    # trail: who changed it, when, and which fields. Opt-in, because it names
    # the people who edited a row to everyone who can open it.
    enable_history = False
    # Per-action view mixins, e.g. {Action.DELETE: [MyDeleteMixin]} — placed
    # after the auth mixins and before the generated base, so they can
    # override and super() into it. HTML views only (see the class docstring):
    # one that refuses someone fails closed off the page (`unevaluated_mixins`).
    view_mixins: dict[Any, list[type]] = {}
    actions = [Action.LIST, Action.CREATE, Action.DETAIL, Action.UPDATE, Action.DELETE]
    breadcrumb_parent: Any = None  # Optional (label, url_name) for parent breadcrumb

    # Display
    displays: list[Any] = []  # List of ListDisplay classes/instances. Empty = legacy auto-detect.
    default_display: Any = None  # Defaults to first in displays
    detail_displays: list[Any] = []  # List of DetailDisplay classes/instances
    list_accessories: list[Any] = []  # ListAccessory instances rendered above the toolbar

    # Form displays
    form_displays: list[Any] = []  # FormDisplay classes/instances (both create + edit)
    create_displays: list[Any] = []  # Create-only (overrides form_displays for create)
    edit_displays: list[Any] = []  # Edit-only (overrides form_displays for edit)
    default_form_display: Any = None  # Defaults to first in resolved list

    # Bulk operations
    bulk_actions: list[Any] = []  # Opt-in: [BulkAction.DELETE, BulkAction.UPDATE]

    # RSS/Atom feeds are NOT a CRUDView flag. The one-flag model feed
    # (`enable_rss`) was removed in 0.25.1 because it published
    # model.objects.all() with no tenancy or visibility hook. Publish a curated
    # apps.feeds.Feed over your own scoped queryset instead (see
    # docs/skills/rss.md); declaring any of the old attributes raises at import
    # in __init_subclass__ so a stale copy fails at startup.

    # API
    enable_api = False  # Opt-in: generate JSON API endpoints alongside HTML views
    api_extra_fields: list[str] = []  # Read-only fields appended to API responses (e.g. ["created_at", "updated_at"])
    api_expand_fields: list[str] = []  # FK fields always expanded as {"id": pk, "name": str(obj)} (e.g. ["category"])
    api_aggregate_fields: list[str] = []  # Numeric fields that support sum/avg/min/max aggregation
    ordering_fields: list[str] = []  # Fields allowed for ?ordering= (defaults to sortable list_fields)
    search_fields: list[str] = []  # Fields for ?q= search (reads from admin_class.search_fields)
    filter_fields: list[str] = []  # Fields for query-param filtering (reads from admin_class.list_filter)
    filter_class: Any = None  # Optional django-filters FilterSet class
    export_formats: list[str] = []  # e.g. ["csv", "json"] — enables ?format= on API list

    # Search exposure — opt-in keyword search via FTS5 (SQLite) /
    # SearchVector+GIN (Postgres) / __icontains (fallback). When
    # enable_search=True, the model joins the unified search index
    # and gets:
    #   - A search_<plural> MCP tool that Claude can call directly
    #   - Results in /smallstack/search/?q= and the topbar Ctrl+K omnibar
    #   - GET /api/search/?q= entries
    # search_fields above is reused for the indexed columns.
    # Optional knobs:
    #   search_display  — field name for the result row title (defaults to str(obj))
    #   search_subtitle — field name for the secondary line (truncated)
    #   search_weight   — {field: int} per-field BM25/ts_rank weight (default 1)
    enable_search = False
    search_display: str | None = None
    search_subtitle: str | None = None
    search_weight: dict | None = None

    # MCP (Model Context Protocol) exposure — opt-in surface for AI clients.
    # When enable_mcp=True, apps.mcp.factory emits list_<base>, get_<singular>,
    # and (when CREATE/UPDATE/DELETE are in `actions`) create_/update_/delete_
    # tools wired through the existing form_class / get_list_queryset / hooks.
    enable_mcp = False
    # Human-readable description for the auto-generated tools. AI clients use
    # this to decide when to call the tool — write it for the LLM, not the dev.
    mcp_description: str | None = None
    # Restrict which CRUD actions become MCP tools. None means "follow
    # `actions`". Use to keep web writes while exposing MCP as read-only.
    mcp_actions: list | None = None
    # A natural key (a slug field) get_/update_/delete_ tools also accept in place
    # of id, for rows other tools already refer to by that name.
    mcp_lookup_field: str | None = None

    @classmethod
    def mcp_not_found_hint(cls, value: Any, request: Any) -> str:
        """Text appended to a get_/update_/delete_ tool's ``not_found`` when it was
        asked for ``mcp_lookup_field=value``: e.g. the row's new key after a
        rename. Return ``""`` (the default) unless the caller may open the row,
        so a not-found never tells anyone more than a missing key does."""
        return ""
    # Per-action description overrides for finer-grained tool descriptions.
    # Default is f"<verb> {mcp_description or model._meta.verbose_name}".
    # Example: {Action.CREATE: "File a brand-new support ticket."}
    mcp_descriptions: dict | None = None
    # Per-field descriptions for the create_/update_ tools' input schema, where a
    # field takes a grammar the type alone doesn't say (a JSON filter, a cron
    # expression). {field name: description}.
    mcp_field_descriptions: dict | None = None
    # Override the noun used in MCP tool names. Defaults keep upstream
    # behaviour: list_<url_base or verbose_name_plural>, get_/create_/
    # update_/delete_<verbose_name>. Set both for a consistent, custom
    # name pair like ("ticket", "tickets") → list_tickets + get_ticket.
    mcp_singular: str | None = None
    mcp_plural: str | None = None

    # Webhook exposure — opt-in OUTBOUND eventing. When enable_webhooks=True, a
    # create/update/delete of this model (via ANY surface — HTML/REST/MCP/sc/raw
    # ORM) is observed by apps.webhooks.signals and fanned out to matching
    # WebhookEndpoints as a signed HTTP POST. This is the inverse of enable_api /
    # enable_mcp: instead of a client calling in, the app calls out on change.
    # The payload reuses the same serialize() the REST API emits.
    enable_webhooks = False
    # Which lifecycle events emit. None => all three. Members are the strings
    # "created" / "updated" / "deleted" (kept as bare strings to avoid importing
    # webhook enums into the framework core).
    webhook_events: list[str] | None = None

    # Related object tabs (reverse FK relations on detail page)
    related_tabs: Any = None  # None=auto-discover, list=explicit accessor names, False=disabled
    related_tabs_exclude: list[str] = []  # Accessor names to exclude from auto-discovery
    related_tabs_paginate_by = 10
    # Accessor names whose rows belong to the parent row, so the parent's page
    # decides who reads them: the related view's login / staff mixins are not
    # applied to these tabs (its permission gate and row scoping still are).
    # tokenmgr's own-token page declares ["request_logs"]. See
    # _visible_related_tabs and docs/skills/crud-views.md "Where the gate holds".
    related_tabs_follow_parent: list[str] = []

    # Legacy/direct config
    form_class: type[Any] | None = None
    queryset: Any = None
    field_formatters: dict[str, Any] = {}  # Deprecated — use field_transforms
    preview_fields: list[str] = []  # Deprecated — use field_transforms
    field_transforms: dict[str, Any] = {}  # {field_name: "transform_name" | ("name", {opts}) | callable}
    column_widths: dict[str, str] | None = None  # Optional {field_name: "30%"} for custom column proportions
    column_labels: dict[str, str] | None = None  # Optional {field_name: "Updated"}: a shorter table header
    wrap_fields: list[str] | None = None  # Optional ["title"]: these table columns wrap instead of clipping with …

    # -- Config resolution: admin_class → legacy attrs → defaults --

    @classmethod
    def _model(cls) -> type[Model]:
        """The configured model, asserted non-None (every routed CRUDView has one)."""
        assert cls.model is not None, f"{cls.__name__} has no model configured"
        return cls.model

    @classmethod
    def _get_url_base(cls) -> str:
        if cls.url_base:
            return cls.url_base
        return cls._model()._meta.model_name or ""

    @classmethod
    def _reverse(cls, url_name: str, **kwargs) -> str:
        """Reverse a URL name, prepending namespace if set."""
        if cls.namespace:
            return reverse(f"{cls.namespace}:{url_name}", **kwargs)
        return reverse(url_name, **kwargs)

    @classmethod
    def _get_list_fields(cls) -> list[str]:
        # Explicit list_fields always wins
        if cls.list_fields:
            return cls.list_fields
        # Try admin_class.list_display
        if cls.admin_class:
            ld = getattr(cls.admin_class, "list_display", ["__str__"])
            if list(ld) != ["__str__"]:
                model_field_names = {f.name for f in cls._model()._meta.get_fields()}
                fields = [f for f in ld if f in model_field_names and f != "pk"]
                if fields:
                    return fields
        return cls.fields or []

    @classmethod
    def _get_list_columns(cls) -> list[str]:
        """UI-only column subset for the list template. Falls back to list_fields.

        Use this to trim the list table without affecting API/CSV/ordering.
        """
        if cls.list_columns:
            return list(cls.list_columns)
        return cls._get_list_fields()

    @classmethod
    def _get_detail_fields(cls) -> list[str]:
        if cls.detail_fields:
            return cls.detail_fields
        # Try admin_class.fields (flat list) or flatten fieldsets
        if cls.admin_class:
            admin_fields = getattr(cls.admin_class, "fields", None)
            if admin_fields:
                return list(admin_fields)
            fieldsets = getattr(cls.admin_class, "fieldsets", None)
            if fieldsets:
                flat = []
                for _name, opts in fieldsets:
                    flat.extend(opts.get("fields", []))
                if flat:
                    return flat
        # Detail is read-only — show all concrete fields, not just form fields.
        # This ensures fields like TextField notes or auto_now_add timestamps
        # appear even when they aren't in list_display.
        from django.db.models import AutoField, BigAutoField, Field, ForeignKey

        all_fields = []
        for f in cls._model()._meta.get_fields():
            if not isinstance(f, (Field, ForeignKey)):
                continue
            if isinstance(f, (AutoField, BigAutoField)):
                continue
            all_fields.append(f.name)
        return all_fields or cls.fields or []

    @classmethod
    def _get_link_field(cls) -> str | None:
        if cls.link_field:
            return cls.link_field
        list_fields = cls._get_list_fields()
        return list_fields[0] if list_fields else None

    @classmethod
    def _resolve_paginate_by(cls) -> int | None:
        """Resolve pagination: explicit paginate_by → admin_class.list_per_page."""
        if cls.paginate_by is not None:
            return cls.paginate_by
        if cls.admin_class:
            return getattr(cls.admin_class, "list_per_page", None)
        return None

    @classmethod
    def page_size_for(cls, request: HttpRequest) -> int | None:
        """The HTML list's page size for *request*: the ``?per_page=`` choice
        when ``page_sizes`` is set, else ``paginate_by``. What list displays
        paginate with (``crud_config.page_size_for(request)``)."""
        if not cls.page_sizes:
            return cls._resolve_paginate_by()
        from .pagination import page_size_from

        return page_size_from(request, tuple(cls.page_sizes))

    @classmethod
    def _get_displays(cls) -> list:
        """Return list of display instances for the list view."""
        if not cls.displays:
            return []
        return [d() if isinstance(d, type) else d for d in cls.displays]

    @classmethod
    def _get_detail_displays(cls) -> list:
        """Return list of display instances for the detail view."""
        if not cls.detail_displays:
            from .displays import DetailGridDisplay

            return [DetailGridDisplay()]
        return [d() if isinstance(d, type) else d for d in cls.detail_displays]

    @classmethod
    def _get_form_displays(cls, action: str = "form") -> list:
        """Return list of form display instances for create or edit.

        Resolution: create_displays/edit_displays → form_displays → empty.
        """
        if action == "create" and cls.create_displays:
            source = cls.create_displays
        elif action == "edit" and cls.edit_displays:
            source = cls.edit_displays
        elif cls.form_displays:
            source = cls.form_displays
        else:
            return []
        return [d() if isinstance(d, type) else d for d in source]

    @classmethod
    def _get_effective_transforms(cls) -> dict[str, Any]:
        """Merge legacy attrs (preview_fields, field_formatters) into field_transforms.

        Priority: explicit field_transforms > preview_fields > field_formatters.
        Emits deprecation warnings when legacy attrs are non-empty.
        """
        merged = {}

        # Legacy: field_formatters → pass callable through
        if cls.field_formatters:
            warnings.warn(
                f"{cls.__name__}.field_formatters is deprecated, use field_transforms instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            for field_name, formatter in cls.field_formatters.items():
                merged[field_name] = formatter

        # Legacy: preview_fields → map to "preview" transform
        if cls.preview_fields:
            warnings.warn(
                f"{cls.__name__}.preview_fields is deprecated, use field_transforms instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            for field_name in cls.preview_fields:
                merged[field_name] = "preview"

        # Explicit field_transforms wins
        merged.update(cls.field_transforms)

        return merged

    @classmethod
    def _get_related_tabs(cls) -> list[dict[str, Any]]:
        """Return list of related tab dicts for reverse FK relations.

        Each dict: {"accessor", "verbose_name", "related_model", "related_crud", "field_name"}
        Only includes relations whose related model has a registered CRUDView.
        """

        if cls.related_tabs is False:
            return []

        from django.db.models.fields.reverse_related import ForeignObjectRel
        from django.urls import NoReverseMatch

        tabs = []
        for rel in cls._model()._meta.get_fields():
            # Reverse FK relations only — narrows rel to ForeignObjectRel, which
            # carries get_accessor_name()/field (a plain Field does not).
            if not isinstance(rel, ForeignObjectRel) or not rel.one_to_many:
                continue
            related_model = rel.related_model
            if related_model is None:
                continue
            related_crud = CRUDView._registry.get(related_model)
            if not related_crud:
                continue
            # Skip registry entries whose URLs aren't wired (e.g. CRUDViews
            # defined only for MCP exposure, or test-only subclasses). They
            # belong in `_registry` for the MCP factory, but they don't have
            # HTML pages to deep-link to.
            try:
                related_crud._reverse(f"{related_crud._get_url_base()}-list")
            except NoReverseMatch:
                continue
            accessor = rel.get_accessor_name()
            # Find the FK field name on the related model
            field_name = rel.field.name if hasattr(rel, "field") else None
            tabs.append(
                {
                    "accessor": accessor,
                    "verbose_name": str(related_model._meta.verbose_name_plural).capitalize(),
                    "related_model": related_model,
                    "related_crud": related_crud,
                    "field_name": field_name,
                }
            )

        # If explicit list, filter and preserve user's order
        if cls.related_tabs is not None:
            by_accessor = {t["accessor"]: t for t in tabs}
            tabs = [by_accessor[a] for a in cls.related_tabs if a in by_accessor]

        # Apply excludes
        if cls.related_tabs_exclude:
            exclude_set = set(cls.related_tabs_exclude)
            tabs = [t for t in tabs if t["accessor"] not in exclude_set]

        return tabs

    @classmethod
    def _resolve_search_fields(cls) -> list[str]:
        """Resolve search fields: explicit → admin_class.search_fields."""
        if cls.search_fields:
            return list(cls.search_fields)
        if cls.admin_class:
            return list(getattr(cls.admin_class, "search_fields", []))
        return []

    @classmethod
    def _resolve_filter_fields(cls) -> list[str]:
        """Resolve filter fields: explicit → admin_class.list_filter."""
        if cls.filter_fields:
            return list(cls.filter_fields)
        if cls.admin_class:
            raw = getattr(cls.admin_class, "list_filter", [])
            # list_filter can contain strings, (field, FilterClass) tuples,
            # or bare filter classes — skip classes we can't resolve to a field name
            resolved = []
            for f in raw:
                if isinstance(f, str):
                    resolved.append(f)
                elif isinstance(f, (list, tuple)) and f:
                    resolved.append(f[0])
                # bare filter classes (e.g. IsLockedOutFilter) are skipped
            return resolved
        return []

    @classmethod
    def _admin_filter_classes(cls) -> list[type]:
        """The ``SimpleListFilter`` subclasses in ``admin_class.list_filter``
        (the bare classes ``_resolve_filter_fields`` leaves out). They filter
        the HTML list, REST and MCP lists with the admin's own ``lookups()`` and
        ``queryset()``."""
        if not cls.admin_class:
            return []
        from django.contrib.admin import SimpleListFilter

        return [
            f
            for f in getattr(cls.admin_class, "list_filter", [])
            if isinstance(f, type) and issubclass(f, SimpleListFilter)
        ]

    @classmethod
    def _admin_instance(cls) -> Any:
        """An instance of ``admin_class`` bound to the default admin site,
        for the admin methods and filters that expect one."""
        from django.contrib import admin

        return cls.admin_class(cls._model(), admin.site)

    @classmethod
    def _resolve_filter_class(cls) -> type | None:
        """Return the filter class, or None."""
        return cls.filter_class

    @classmethod
    def _resolve_export_formats(cls) -> list[str]:
        """Return enabled export formats."""
        return cls.export_formats or []

    # -- Hooks for subclass overrides --

    @classmethod
    def uses_model_permissions(cls) -> bool:
        """Whether this view checks Django model permissions. Reads
        ``model_permissions``; Explorer overrides it to read its setting."""
        return bool(cls.model_permissions)

    @classmethod
    def has_model_permission(cls, request, action: str) -> bool:
        """Whether ``request.user`` may ``action`` ("view", "add", "change" or
        "delete") this model: the view's ``required_permission`` and any
        ``PermissionRequiredMixin`` in ``mixins`` first, then, when
        ``model_permissions`` is on, the model permission for ``action``.

        The model-wide half of authorization, checked on every surface before
        the row is fetched. ``can_update`` / ``can_delete`` /
        ``check_object_permission`` remain the per-row half.
        """
        if not cls.passes_required_permission(request):
            return False
        user = getattr(request, "user", None)
        # A group-limited token is always asked: what it may do is only what its
        # groups grant, whatever this view asks of everyone else.
        if not cls.uses_model_permissions() and not is_limited(user):
            return True
        return has_model_permission(user, cls._model(), action)

    @classmethod
    def passes_required_permission(cls, request) -> bool:
        """Whether ``request.user`` passes ``required_permission`` and the
        ``permission_required`` of any ``PermissionRequiredMixin`` in ``mixins``
        (so REST, MCP and search ask what the page's mixin asks). True when
        neither is declared; False when a callable raises."""
        user = getattr(request, "user", None)
        for perms in _mixin_permissions_required(cls._resolved_mixins()):
            if user is None or not user.has_perms(perms):
                return False
        return passes_gate(cls.required_permission, request, owner=cls.__name__)

    @classmethod
    def missing_permission(cls, request) -> str | None:
        """What ``request.user`` lacks to pass :meth:`passes_required_permission`,
        as a phrase every surface puts in its refusal ("You don't have …",
        "<user> lacks …"), or ``None`` when it passes. Names the permissions
        when they're strings; a callable gate is named by its view."""
        if cls.passes_required_permission(request):
            return None
        user = getattr(request, "user", None)
        wanted: list[str] = [p for perms in _mixin_permissions_required(cls._resolved_mixins()) for p in perms]
        gate = cls.required_permission
        if isinstance(gate, str):
            wanted.append(gate)
        elif gate is not None and not callable(gate):
            wanted.extend(gate)
        active = user is not None and getattr(user, "is_active", False)
        missing = [p for p in dict.fromkeys(wanted) if not (active and user is not None and user.has_perm(p))]
        if missing:
            return f"the permission {cls.__name__} requires ({', '.join(missing)})"
        return f"the permission {cls.__name__} requires (its required_permission check refused)"

    @classmethod
    def narrows_access(cls) -> bool:
        """Whether this view gates on more than login or staff: a
        ``required_permission``, a plain ``PermissionRequiredMixin``, a mixin
        only the page can evaluate, or a gate in ``view_mixins``. Surfaces that
        don't go through the view (a ``@dataset`` over the same model) ask this
        to know a gate exists."""
        mixins = cls._resolved_mixins()
        return bool(
            cls.required_permission is not None
            or _mixin_permissions_required(mixins)
            or any(_mixin_narrows_unseen(m) for m in mixins)
            or cls._view_mixin_gates()
        )

    @classmethod
    def _view_mixin_gates(cls) -> list[type]:
        """The ``view_mixins`` entries that refuse someone the view-wide
        ``mixins`` admit (see :func:`_mixin_gates_an_action`), in order."""
        wide = cls._resolved_mixins()
        out: list[type] = []
        for extra in (cls.view_mixins or {}).values():
            for m in extra:
                if m not in out and _mixin_gates_an_action(m, wide):
                    out.append(m)
        return out

    @classmethod
    def _overrides_has_model_permission(cls) -> bool:
        """Whether the view states its own gate by overriding
        :meth:`has_model_permission` (which every surface asks, per action)."""
        base = CRUDView.__dict__["has_model_permission"].__func__
        return getattr(cls.has_model_permission, "__func__", None) is not base

    @classmethod
    def unevaluated_mixins(cls) -> list[type]:
        """The mixins that narrow access in a way REST, MCP and search can't
        evaluate, when nothing else says what they require.

        Those surfaces don't run mixins. They understand ``LoginRequiredMixin``,
        ``StaffRequiredMixin`` and a plain ``PermissionRequiredMixin`` in
        ``mixins``; a mixin with its own ``test_func`` / ``get_test_func`` (a
        ``StaffRequiredMixin`` subclass that adds a ``has_perm``, any
        ``UserPassesTestMixin``), its own ``has_permission`` or its own
        ``dispatch`` is something they can't see. Unless the view declares
        ``required_permission`` or overrides ``has_model_permission``, those
        surfaces refuse it, rather than serve what the page refuses.

        A gate in ``view_mixins`` (any of the above, or a plain permission,
        staff or login mixin on one action) is per action, which
        ``required_permission`` can't say: only an override of
        ``has_model_permission(request, action)`` clears it. Empty means the
        off-page surfaces check everything the page checks.
        """
        if cls._overrides_has_model_permission():
            return []  # the view states its own gate on every surface, per action
        per_action = cls._view_mixin_gates()
        if cls.required_permission is not None:
            return per_action
        wide = [m for m in cls._resolved_mixins() if _mixin_narrows_unseen(m)]
        return wide + [m for m in per_action if m not in wide]

    @classmethod
    def off_page_refusal(cls) -> str | None:
        """Why REST, MCP, search, ``sc --user``, related tabs and Explorer
        refuse this view outright, or ``None``. See :meth:`unevaluated_mixins`."""
        unseen = cls.unevaluated_mixins()
        if not unseen:
            return None
        names = ", ".join(m.__name__ for m in unseen)
        if set(unseen) & set(cls._view_mixin_gates()):
            return (
                f"{cls.__name__} is narrowed per action by {names} in view_mixins, which this surface can't "
                "evaluate; override has_model_permission(request, action) on the CRUDView so every surface "
                "checks the same thing"
            )
        return (
            f"{cls.__name__} is narrowed by {names}, which this surface can't evaluate; "
            "declare required_permission on the CRUDView so every surface checks the same thing"
        )

    @classmethod
    def gate_refusal(cls, request, action: str = "view", *, mixins: bool = True) -> str | None:
        """Why this view's gate refuses ``request.user`` ``action`` on its model,
        or ``None``: the one model-wide gate a surface that doesn't run this
        view's mixins asks before it shows the model's rows (another view's
        related tab, Explorer). In order: :meth:`off_page_refusal`, the
        view-wide login / staff mixins, :meth:`missing_permission`, then
        :meth:`has_model_permission` for ``action``. ``request`` may carry only
        ``.user``. ``mixins=False`` leaves out the login / staff step, for a
        surface whose own page already decided who may open it (a related
        tab: a member's own token page lists that token's request log, though
        the request log's own view is staff-only)."""
        from django.contrib.auth.mixins import LoginRequiredMixin

        from .mixins import StaffRequiredMixin

        refusal = cls.off_page_refusal()
        if refusal:
            return refusal
        user = getattr(request, "user", None)
        for m in cls._resolved_mixins() if mixins else []:
            if not isinstance(m, type):
                continue
            if issubclass(m, LoginRequiredMixin) and not getattr(user, "is_authenticated", False):
                return "Sign-in required"
            if issubclass(m, StaffRequiredMixin) and not getattr(user, "is_staff", False):
                return "Staff access required"
        missing = cls.missing_permission(request)
        if missing:
            return f"You don't have {missing}"
        if not cls.has_model_permission(request, action):
            return f"You need the {action} permission on {cls._model().__name__}"
        return None

    @classmethod
    def check_cascade_permission(cls, obj, request) -> None:
        """Refuse (403) a delete that would cascade into rows of an
        admin-registered model the user may not delete — Django admin's rule.
        Runs only with ``model_permissions`` on, or for a group-limited token;
        called by every delete surface."""
        if not cls.uses_model_permissions() and not is_limited(getattr(request, "user", None)):
            return
        from .deletion import summarize_deletion

        needed = summarize_deletion(obj, user=getattr(request, "user", None), names=False).perms_needed
        if needed:
            raise Refusal(
                f"Deleting this also deletes {', '.join(needed)}, which you don't have permission to delete."
            )

    @classmethod
    def permitted_actions(cls, request) -> list[Action]:
        """The configured ``actions`` this request's user may take."""
        return [a for a in cls.actions if cls.has_model_permission(request, ACTION_PERMISSION[a])]

    @classmethod
    def permitted_bulk_actions(cls, request) -> list[BulkAction]:
        """The configured ``bulk_actions`` this request's user may take.

        A bulk action is the matching single action N times, so it also needs
        that action in ``actions``: a view without ``Action.DELETE`` (a
        read-only one) never bulk-deletes, whatever ``bulk_actions`` says.
        """
        return [
            a
            for a in cls.bulk_actions
            if BULK_ACTION_REQUIRES[a] in cls.actions
            and cls.has_model_permission(request, BULK_ACTION_PERMISSION[a])
        ]

    @classmethod
    def _visible_related_tabs(cls, request) -> list[dict[str, Any]]:
        """Related tabs, less any whose rows the user may not view.

        A tab lists another model's rows, so it asks that model's CRUDView the
        same full gate its own pages and REST ask (:meth:`gate_refusal` for
        ``view``: its login / staff mixins, its ``required_permission``, a
        translated ``PermissionRequiredMixin``, its ``model_permissions`` or
        ``has_model_permission`` override, and fail-closed for a mixin no
        other surface can evaluate). A staff-only child stays staff-only
        through any parent.

        The one exception is stated by the parent, per tab:
        ``related_tabs_follow_parent`` names tabs whose rows belong to the
        parent row (a token's request log), so the parent's page, which
        already decided who opens this row, stands in for the child's login /
        staff mixins. The child's permission gate still applies.

        With ``model_permissions`` on here too, it also needs view permission
        on that model, whatever its own CRUDView says.
        """
        follow = set(cls.related_tabs_follow_parent or [])
        tabs = [
            t
            for t in cls._get_related_tabs()
            if t["related_crud"].gate_refusal(request, "view", mixins=t["accessor"] not in follow) is None
        ]
        if not cls.uses_model_permissions():
            return tabs
        user = getattr(request, "user", None)
        return [t for t in tabs if has_model_permission(user, t["related_model"], "view")]

    @staticmethod
    def _related_tab_rows(obj, tab: dict[str, Any], request) -> Any:
        """The rows a related tab lists (and counts): the parent's children,
        scoped by the related view's own :meth:`get_detail_queryset` for this
        user, the hook that scopes a single row of that model on its own
        pages. A tab never lists a row whose own detail page would 404, and an
        unscoped child lists every child, as before."""
        qs = getattr(obj, tab["accessor"]).all()
        return tab["related_crud"].get_detail_queryset(qs, request)

    @classmethod
    def can_update(cls, obj, request) -> bool:
        """Return True if the user can update this object. Override for row-level perms."""
        return True

    @classmethod
    def can_delete(cls, obj, request) -> bool:
        """Return True if the user can delete this object. Override for row-level perms."""
        return True

    @classmethod
    def row_actions(cls, obj, request, default_actions):
        """Per-row hook to filter the actions rendered for ``obj`` in the
        list view (TableDisplay et al.).

        Receives the default action list (each item is a dict with at
        least ``url`` and ``label``; delete actions also carry
        ``is_delete: True``) and returns whatever subset should render
        for this row. Override to hide e.g. ``Delete`` for the current
        user's own row, or to suppress ``Edit`` for archived items.

        Default: return the full list unchanged.

        Example — protect against self-delete on a User CRUDView::

            @classmethod
            def row_actions(cls, obj, request, default_actions):
                if request and obj.pk == getattr(request.user, "pk", None):
                    return [a for a in default_actions if not a.get("is_delete")]
                return default_actions

        A delete action may also carry ``confirm_modal`` (the modal's title):
        TableDisplay then loads the view's own delete confirmation into the
        global stat modal over htmx instead of the generic "Are you sure?"
        box — so the view must answer an ``HX-Request`` GET with a fragment
        (see apps/dashboards MetricCRUDView for a confirmation that lists
        what deleting would break)::

            for a in default_actions:
                if a.get("is_delete"):
                    a["confirm_modal"] = f"Delete {obj}?"

        Note: ``can_update`` / ``can_delete`` still gate the actual write
        when the action is invoked. ``row_actions`` is the *render-time*
        filter — using it alone leaves the action endpoint callable
        directly via URL; pair both for defense in depth.
        """
        return default_actions

    @classmethod
    def row_link_url(cls, obj, request):
        """Per-row hook for where the list view's link column points.

        By default a row's name links to the detail page (or the edit page when the
        CRUDView has no DETAIL action). Override to send rows somewhere else — e.g.
        link a monitored-endpoint row to its status timeline instead of its edit form.
        Return ``None`` to keep the default target.
        """
        return None

    @classmethod
    def get_list_queryset(cls, qs, request):
        """Filter the list queryset per-request. Override for tenant scoping, etc."""
        return qs

    @classmethod
    def get_detail_queryset(cls, qs, request):
        """Scope a SINGLE-object fetch (detail / edit / delete / related tab).

        Defaults to :meth:`get_list_queryset` so a row hidden from the list is
        not silently readable — or editable — at its own URL. Override only when
        the list hook does list-specific work you don't want on a detail load
        (e.g. approvals' lazy expiry sweep); keep the *scoping* identical.
        """
        return cls.get_list_queryset(qs, request)

    @classmethod
    def apply_filter(cls, qs, field_name, value, request):
        """Override how ONE ``filter_fields`` entry narrows the queryset.

        Return a queryset to take over, or ``NotImplemented`` (the default) to
        let the built-in per-type handling run. Applies to the HTML list, the
        REST list and the generated MCP ``list_*`` tool, so ``?status=pending``
        means the same thing on all three.

        Exists because a stored column is not always the value the rest of the
        page reasons about. Approvals' expiry is lazy, so an overdue row's
        ``status`` is still ``"pending"`` in the database until a sweep flips it —
        which had ``?status=pending`` listing 905 rows beside its own "Pending"
        stat card reading 5. Whatever a card counts and whatever the filter
        selects should be *one* expression; this is where you say so.
        """
        return NotImplemented

    @classmethod
    def check_object_permission(cls, obj, request) -> None:
        """Per-object authorization for EVERY single-object surface.

        Raise :class:`~django.core.exceptions.PermissionDenied` (403) or
        :class:`~django.http.Http404` to refuse. Called once the object has been
        fetched, from detail, edit, delete, field-preview, related-tab, the REST
        detail/update/delete handlers, the bulk-action view and the generated MCP
        ``get_*``/``update_*``/``delete_*`` tools — so a check written here cannot
        be bypassed by reaching for a less-travelled route.

        Use it instead of overriding a single view's ``get_object``: that covers
        one of the five generated single-object bases, which is how
        ``/…/<pk>/related/<accessor>/`` leaked another user's child rows while the
        detail page beside it correctly answered 403.

        Prefer :meth:`get_detail_queryset` when "not yours" should read as 404
        (existence is a secret). Use this hook when it should read as 403, or
        when the rule is not expressible as a queryset filter.

        **The default enforces ``can_update`` / ``can_delete`` on write
        surfaces.** Those two hooks used to decide only which buttons render:
        REST, MCP and the bulk views consulted them, but the HTML edit and
        delete views did not, so a CRUDView that implemented ``can_update``
        and stopped there still accepted a non-owner's POST to ``…/edit/``.
        Now a request on the edit or delete route (any method — a form you
        cannot submit must not render either) or any non-GET method is
        refused with 403 unless the matching hook says yes. Override this
        method to replace the rule (call ``super()`` to keep it).
        """
        cls.enforce_write_hooks(obj, request)

    @classmethod
    def enforce_write_hooks(cls, obj, request) -> None:
        """Raise 403 on a write surface the ``can_update`` / ``can_delete``
        hooks refuse. The default body of :meth:`check_object_permission`;
        split out so an override can keep it with one call."""

        method = (getattr(request, "method", "GET") or "GET").upper()
        tail = (getattr(request, "path", "") or "").rstrip("/").rsplit("/", 1)[-1]
        if tail == "bulk":
            return  # the bulk views check the hooks per object themselves
        if tail == "delete" or method == "DELETE":
            if not cls.can_delete(obj, request):
                raise Refusal("You may not delete this record.")
        elif tail == "edit" or method in ("POST", "PUT", "PATCH"):
            if not cls.can_update(obj, request):
                raise Refusal("You may not change this record.")

    @classmethod
    def on_form_valid(cls, request, form, obj, is_create=False):
        """Hook called after successful create/update. Override for side effects."""
        pass

    @classmethod
    def on_delete(cls, request, obj) -> None:
        """Hook called just before ``obj.delete()`` on EVERY delete surface — the
        HTML delete view, HTML bulk delete, the REST detail route, REST bulk
        delete and the MCP ``delete_*`` tool — inside the same transaction, so if the delete fails
        (a protected FK, say) whatever this hook did is rolled back. Override
        to clean up what points at ``obj`` (apps/dashboards removes a deleted
        metric's dashboard cards and report rows). Permissions are already
        checked when it runs."""
        pass

    @classmethod
    def can_bulk_update_fields(cls) -> list[str]:
        """Return list of field names allowed for bulk update. Override to restrict."""
        return cls.fields or []

    @classmethod
    def _get_queryset(cls):
        if cls.queryset is not None:
            return cls.queryset.all()
        return cls.model.objects.all()

    @classmethod
    def _get_template_names(cls, suffix):
        """Return template list with instance → app → default fallback.

        Resolution order (first match wins):
        1. {namespace}/crud/{model}_{suffix}.html  — instance-specific override
        2. {app_label}/crud/{model}_{suffix}.html  — shared custom template
        3. smallstack/crud/object_{suffix}.html     — default

        Named Explorer instances inherit shared custom templates from step 2
        automatically. Only add a step-1 template when an instance needs its
        own version of a view for that model.
        """
        app_label = cls.model._meta.app_label
        model_name = cls.model._meta.model_name

        templates = []

        # Instance-specific override (only for named child sites)
        if cls.namespace:
            templates.append(f"{cls.namespace}/crud/{model_name}_{suffix}.html")
            if suffix in ("create", "edit"):
                templates.append(f"{cls.namespace}/crud/{model_name}_form.html")

        # Shared app-level custom template
        templates.append(f"{app_label}/crud/{model_name}_{suffix}.html")
        if suffix in ("create", "edit"):
            templates.append(f"{app_label}/crud/{model_name}_form.html")

        # Default
        templates.append(f"smallstack/crud/object_{suffix}.html")
        if suffix in ("create", "edit"):
            templates.append("smallstack/crud/object_form.html")

        return templates

    @classmethod
    def _make_form_class(cls):
        """Auto-generate a ModelForm with proper widgets and styling."""
        _model = cls.model
        _fields = cls.fields

        # Drop non-editable model fields (auto_now / auto_now_add / AutoField pk)
        # from the generated form. Listing one in `fields` — natural for a
        # read-only ingest/audit column — otherwise makes the ModelForm metaclass
        # raise FieldError, which surfaces as a 500 on /api/schema for a view that
        # may not even expose create/update. Such fields stay available for
        # display and `api_extra_fields`; they simply can't be form inputs.
        if isinstance(_fields, (list, tuple)):
            _non_editable = {
                f.name
                for f in _model._meta.get_fields()
                if hasattr(f, "editable") and not f.editable
            }
            _fields = [f for f in _fields if f not in _non_editable]

        class AutoCRUDForm(forms.ModelForm):
            class Meta:
                model = _model
                fields = _fields

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                for field in self.fields.values():
                    widget = field.widget
                    # Date/time fields: use native browser widgets
                    if isinstance(widget, forms.DateTimeInput):
                        field.widget = forms.DateTimeInput(
                            attrs={"type": "datetime-local", **widget.attrs},
                            format="%Y-%m-%dT%H:%M",
                        )
                        field.input_formats = ["%Y-%m-%dT%H:%M"]
                    elif isinstance(widget, forms.DateInput):
                        field.widget = forms.DateInput(
                            attrs={"type": "date", **widget.attrs},
                            format="%Y-%m-%d",
                        )
                        field.input_formats = ["%Y-%m-%d"]
                    elif isinstance(widget, forms.TimeInput):
                        field.widget = forms.TimeInput(
                            attrs={"type": "time", **widget.attrs},
                            format="%H:%M",
                        )
                        field.input_formats = ["%H:%M"]
                    elif isinstance(
                        widget,
                        (
                            forms.TextInput,
                            forms.EmailInput,
                            forms.URLInput,
                            forms.NumberInput,
                            forms.PasswordInput,
                            forms.Textarea,
                        ),
                    ):
                        widget.attrs.setdefault("class", "vTextField")

        return AutoCRUDForm

    @classmethod
    def _resolved_mixins(cls) -> list:
        """The effective auth mixins for every generated view (HTML + REST).

        Secure by default: an unset ``mixins`` (``None``) requires login; set
        ``public = True`` for anonymous access. An explicit ``mixins`` list
        (including ``[]`` or ``[StaffRequiredMixin]``) always wins — this only
        changes the behavior of a view that set *neither*.
        """
        if cls.mixins is not None:
            return list(cls.mixins)
        if cls.public:
            return []
        from django.contrib.auth.mixins import LoginRequiredMixin

        return [LoginRequiredMixin]

    @classmethod
    def _pk_converter(cls):
        """The URL path converter for this model's pk: ``int``, ``uuid`` or ``str``.

        The HTML routes used a bare ``<pk>`` (the ``str`` converter), so a
        non-numeric segment — a crawler, a stale link, ``/requests/search/`` —
        reached the ORM and raised ``ValueError: Field 'id' expected a number but
        got 'search'``, i.e. a 500 in error monitoring for every CRUDView in the
        project. The REST routes always used ``<int:pk>`` and 404'd correctly;
        this makes the HTML routes agree.

        Note the ``uuid`` converter accepts only the **canonical** dashed
        lowercase spelling, so a non-canonical UUID in a bookmark or a log link
        404s where a bare ``<pk>`` used to resolve it. That is a deliberate
        tightening, recorded in ``UPGRADING.md``; ``_coerce_pks`` is deliberately
        laxer for bulk ``ids``, which are data rather than routes.
        """
        field = cls.model._meta.pk
        # A FK/O2O primary key (multi-table inheritance — the ordinary way to get
        # one) reports its OWN internal type, not the column's, so it fell
        # through to `str:` while the underlying column is an integer — the
        # original 500 surviving for that pk class. Follow the relation to the
        # field that actually stores the value.
        seen: set[Any] = set()
        while field.is_relation and field.target_field is not field:
            if id(field) in seen:  # pathological self-reference; stop rather than spin
                break
            seen.add(id(field))
            field = field.target_field
        internal = field.get_internal_type()
        if internal in {
            "AutoField",
            "BigAutoField",
            "SmallAutoField",
            "IntegerField",
            "BigIntegerField",
            "SmallIntegerField",
            "PositiveIntegerField",
            "PositiveBigIntegerField",
            "PositiveSmallIntegerField",
        }:
            return "int:"
        if internal == "UUIDField":
            return "uuid:"
        return "str:"

    @classmethod
    def _coerce_pks(cls, raw):
        """Coerce a list of wire pks to this model's pk type, or raise ValueError.

        The bulk paths hardcoded ``int(pk)``, so a UUID-pk model's bulk action was
        unusable — a flat ``400 Invalid IDs`` — which is the same asymmetry
        ``_pk_converter`` removed from the routes: the URLs learned the pk type,
        the bulk view did not. Uses the model field's own converter, so it follows
        whatever pk class the model declares.
        """
        field = cls.model._meta.pk
        return [field.to_python(pk) for pk in raw]

    @classmethod
    def _make_view(cls, base_class):
        """Create a view class with mixins applied."""
        name = f"{cls.model.__name__}{base_class.__name__.lstrip('_')}"
        action = _BASE_ACTIONS.get(base_class)
        extra = list(cls.view_mixins.get(action, [])) if action is not None else []
        bases = tuple(cls._resolved_mixins()) + tuple(extra) + (base_class,)
        resolved_paginate_by = cls._resolve_paginate_by()
        # When displays are configured, the display handles pagination —
        # skip Django's built-in paginate_by.
        if base_class is _CRUDListBase and cls.displays:
            resolved_paginate_by = None
        return type(
            name,
            bases,
            {
                "model": cls.model,
                "paginate_by": resolved_paginate_by,
                "crud_config": cls,
            },
        )

    @classmethod
    def get_urls(cls):
        """Generate URL patterns for configured actions."""
        # Register model→CRUDView mapping for related tabs discovery.
        # First-wins (see _registry docstring): don't displace a previously-
        # registered class for the same model.
        CRUDView._registry.setdefault(cls.model, cls)

        url_base = cls._get_url_base()
        # Typed pk converter so a non-numeric segment 404s instead of 500ing
        # inside the ORM.
        pk = f"<{cls._pk_converter()}pk>"
        urls = []

        if Action.LIST in cls.actions:
            view = cls._make_view(_CRUDListBase)
            urls.append(path(f"{url_base}/", view.as_view(), name=f"{url_base}-list"))
            preview_view = cls._make_view(_CRUDFieldPreviewBase)
            urls.append(
                path(
                    f"{url_base}/{pk}/field-preview/<str:field_name>/",
                    preview_view.as_view(),
                    name=f"{url_base}-field-preview",
                )
            )

        if Action.CREATE in cls.actions:
            view = cls._make_view(_CRUDCreateBase)
            urls.append(path(f"{url_base}/new/", view.as_view(), name=f"{url_base}-create"))

        # Bulk action endpoints (opt-in) — must be before <pk>/ detail catch-all
        if cls.bulk_actions:
            bulk_view_cls = type(
                f"{cls.model.__name__}BulkAction",
                (_CRUDBulkActionView,),
                {"crud_config": cls},
            )
            urls.append(path(f"{url_base}/bulk/", bulk_view_cls.as_view(), name=f"{url_base}-bulk"))
            if BulkAction.UPDATE in cls.bulk_actions:
                urls.append(
                    path(
                        f"{url_base}/bulk/update-form/",
                        _make_bulk_update_form_view(cls),
                        name=f"{url_base}-bulk-update-form",
                    )
                )

        if Action.DETAIL in cls.actions:
            view = cls._make_view(_CRUDDetailBase)
            urls.append(path(f"{url_base}/{pk}/", view.as_view(), name=f"{url_base}-detail"))

            if cls.enable_history:
                history_view = cls._make_view(_CRUDHistoryBase)
                urls.append(path(f"{url_base}/{pk}/history/", history_view.as_view(), name=f"{url_base}-history"))

            # Related tabs endpoint (lazy HTMX loading)
            if cls.related_tabs is not False:
                related_view = cls._make_view(_CRUDRelatedTabBase)
                urls.append(
                    path(
                        f"{url_base}/{pk}/related/<str:accessor>/",
                        related_view.as_view(),
                        name=f"{url_base}-related-tab",
                    )
                )

        if Action.UPDATE in cls.actions:
            view = cls._make_view(_CRUDUpdateBase)
            urls.append(path(f"{url_base}/{pk}/edit/", view.as_view(), name=f"{url_base}-update"))

        if Action.DELETE in cls.actions:
            view = cls._make_view(_CRUDDeleteBase)
            urls.append(path(f"{url_base}/{pk}/delete/", view.as_view(), name=f"{url_base}-delete"))

        # API endpoints (opt-in per CRUDView, and gated site-wide by
        # SMALLSTACK_API_ENABLED — off ⇒ enable_api is a no-op, registry stays empty).
        from django.conf import settings

        if cls.enable_api and getattr(settings, "SMALLSTACK_API_ENABLED", True):
            from .api import build_api_urls

            urls.extend(build_api_urls(cls))

        return urls
