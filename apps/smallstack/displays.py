"""Display protocol for SmallStack CRUD views.

Display classes render a dataset into a visual format. CRUDView provides
the data; the display class renders it.

Built-in displays:
    List:   TableDisplay, CardDisplay, AvatarCardDisplay, CalendarDisplay
    Detail: DetailTableDisplay, DetailFormDisplay, DetailGridDisplay, DetailCardDisplay
    Form:   DefaultFormDisplay, SectionedFormDisplay

List accessories (rendered above the toolbar):
    ListAccessory (base), StatsAccessory

Dashboard widgets (rendered on /smallstack/):
    DashboardWidget (base)
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.http import HttpRequest

# A display "field" reference resolved by _resolve_field(): a field/dotted-path
# name, or a callable(obj) computing the value. None means "unset".
FieldRef = str | Callable[[Any], Any] | None

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def paginate_queryset(queryset: Any, paginate_by: int | None, request: HttpRequest) -> dict[str, Any]:
    """Paginate a queryset and return context dict for templates.

    Returns a dict with object_list, page_obj, paginator, is_paginated,
    and paginate_by — ready to context.update() in any display.

    If paginate_by is falsy, returns {"object_list": queryset} unchanged.
    """
    if not paginate_by:
        return {"object_list": queryset}

    # Delegate to the canonical helper so the four display attributes are
    # attached in exactly one place (see pagination.attach_display_helpers).
    from .pagination import paginate_queryset as _paginate_page

    page_obj = _paginate_page(queryset, request, page_size=paginate_by)
    return {
        "object_list": page_obj.object_list,
        "page_obj": page_obj,
        "paginator": page_obj.paginator,
        "is_paginated": page_obj.has_other_pages(),
        "paginate_by": paginate_by,
    }


def build_palette_context(displays: list[Any], active_display: Any, request: HttpRequest) -> dict[str, Any]:
    """Build structured palette context used by all action types.

    Returns a dict with:
        displays: list of {name, icon, active, url}
        active: name of the active display
        show_palette: whether the palette should be shown
    """
    items = []
    for d in displays:
        items.append(
            {
                "name": d.name,
                "icon": d.icon,
                "active": d.name == active_display.name,
                "url": f"?display={d.name}",
            }
        )
    show = getattr(active_display, "show_palette", True) and len(displays) > 1
    return {
        "displays": items,
        "active": active_display.name,
        "show_palette": show,
    }


# ---------------------------------------------------------------------------
# List displays
# ---------------------------------------------------------------------------


class ListDisplay:
    """Base class for list view displays.

    Subclass this to create custom list displays (maps, charts, etc.).
    CRUDView picks the active display and calls get_context() to build
    template context, then renders template_name inside the list view.

    Class attributes:
        supports_bulk: If False, the list page hides bulk-select UI when
            this display is active (e.g. map views, charts, custom layouts
            where per-row checkboxes don't fit).
    """

    name = ""
    icon = ""
    template_name = ""
    supports_bulk: bool = True

    def get_context(self, queryset: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Return additional template context for rendering this display."""
        return {}


class DetailDisplay:
    """Base class for detail view displays.

    Subclass this to create alternative detail renderings (maps, etc.).
    """

    name = ""
    icon = ""
    template_name = ""

    def get_context(self, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Return additional template context for rendering this display."""
        return {}


class DetailTableDisplay(DetailDisplay):
    """Default detail view — vertical key/value table ({% crud_detail %} tag)."""

    name = "table"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M3 3v18h18V3H3zm8 16H5v-6h6v6zm0-8H5V5h6v6zm8 8h-6v-6h6v6zm0-8h-6V5h6v6z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/detail_table.html"


class DetailFormDisplay(DetailDisplay):
    """Form-style detail view — renders fields as readonly form inputs."""

    name = "form"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M14 2H6c-1.1 0-1.99.9-1.99 2L4 20c0 1.1.89 2 1.99 2H18c1.1 '
        '0 2-.9 2-2V8l-6-6zm2 16H8v-2h8v2zm0-4H8v-2h8v2zm-3-5V3.5L18.5 9H13z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/detail_form.html"

    def get_context(self, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        from apps.smallstack.templatetags.crud_tags import _get_field_label, _get_field_value

        detail_fields = crud_config._get_detail_fields() or []
        field_transforms = crud_config._get_effective_transforms()

        field_rows = []
        for field_name in detail_fields:
            label = _get_field_label(obj.__class__, field_name)
            # Plain booleans pass through RAW so the template renders ✓/— itself.
            # (The formatter pre-renders a bool to a "✓"/"—" *string*, which the
            # template then re-tested as truthy → every boolean showed ✓.) Boolean
            # *choice* fields still go through the formatter for their display label.
            raw = getattr(obj, field_name, None)
            is_bool = isinstance(raw, bool) and getattr(obj, f"get_{field_name}_display", None) is None
            value = raw if is_bool else _get_field_value(obj, field_name, field_transforms)
            field_rows.append({"label": label, "value": value, "is_bool": is_bool})

        return {"field_rows": field_rows}


class DetailGridDisplay(DetailDisplay):
    """Two-column grid detail view — label in left column, boxed value in right."""

    name = "grid"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M3 3v18h18V3H3zm7 16H5v-3h5v3zm0-5H5v-3h5v3zm0-5H5V6h5v3z'
        'm9 10h-7v-3h7v3zm0-5h-7v-3h7v3zm0-5h-7V6h7v3z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/detail_grid.html"

    def get_context(self, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        from apps.smallstack.templatetags.crud_tags import _get_field_label, _get_field_value

        detail_fields = crud_config._get_detail_fields() or []
        field_transforms = crud_config._get_effective_transforms()

        field_rows = []
        for field_name in detail_fields:
            label = _get_field_label(obj.__class__, field_name)
            # Plain booleans pass through RAW so the template renders ✓/— itself.
            # (The formatter pre-renders a bool to a "✓"/"—" *string*, which the
            # template then re-tested as truthy → every boolean showed ✓.) Boolean
            # *choice* fields still go through the formatter for their display label.
            raw = getattr(obj, field_name, None)
            is_bool = isinstance(raw, bool) and getattr(obj, f"get_{field_name}_display", None) is None
            value = raw if is_bool else _get_field_value(obj, field_name, field_transforms)
            field_rows.append({"label": label, "value": value, "is_bool": is_bool})

        return {"field_rows": field_rows}


class DetailCardDisplay(DetailDisplay):
    """Two-column profile-style detail: image on left, fields on right.

    Usage:
        detail_displays = [
            DetailTableDisplay,
            DetailCardDisplay(image_field="profile_photo"),
        ]

    If no image_field is set or the field is empty, falls back to an
    icon placeholder on the left.
    """

    name = "card"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4z'
        'm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/detail_card.html"

    def __init__(self, image_field: str | None = None) -> None:
        self.image_field = image_field

    def get_context(self, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Build field rows and resolve image URL."""
        from apps.smallstack.templatetags.crud_tags import _get_field_label, _get_field_value

        detail_fields = crud_config._get_detail_fields() or []
        field_transforms = crud_config._get_effective_transforms()

        # Resolve image
        image_url = None
        if self.image_field:
            image_file = getattr(obj, self.image_field, None)
            if image_file:
                try:
                    image_url = image_file.url
                except ValueError:
                    pass

        # Build field rows, excluding the image field
        field_rows = []
        for field_name in detail_fields:
            if field_name == self.image_field:
                continue
            label = _get_field_label(obj.__class__, field_name)
            value = _get_field_value(obj, field_name, field_transforms)
            field_rows.append({"label": label, "value": value})

        return {
            "image_url": image_url,
            "field_rows": field_rows,
        }


class TableDisplay(ListDisplay):
    """Basic HTML table display using the {% crud_table %} template tag."""

    name = "table"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M3 3v18h18V3H3zm8 16H5v-6h6v6zm0-8H5V5h6v6zm8 8h-6v-6h6v6zm0-8h-6V5h6v6z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/table.html"

    def get_context(self, queryset: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Paginate the queryset for the basic table display."""
        return paginate_queryset(queryset, crud_config.page_size_for(request), request)


def _resolve_field(obj: Any, path: Any) -> Any:
    """Resolve a field reference: callable, dotted path ('user.username'), or attr name.

    Returns None if any segment is missing.
    """
    if path is None:
        return None
    if callable(path):
        return path(obj)
    value = obj
    for part in str(path).split("."):
        value = getattr(value, part, None)
        if value is None:
            return None
    return value


def _resolve_image_url(obj: Any, path: FieldRef) -> str | None:
    """Resolve an ImageField-style reference to its .url (or None)."""
    image = _resolve_field(obj, path)
    if not image:
        return None
    try:
        return image.url
    except (ValueError, AttributeError):
        return None


def _derive_initials(text: str, n: int = 2) -> str:
    """Derive up-to-N-letter initials from a string (e.g. 'Jane Doe' -> 'JD')."""
    if not text:
        return "?"
    parts = [p for p in str(text).strip().split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[-1][0]).upper()
    return str(text)[:n].upper()


class CardDisplay(ListDisplay):
    """Grid-of-cards base display — peer to TableDisplay.

    Handles the grid wrapper, pagination, bulk-select checkbox, pk, and
    detail URL for each card. Subclasses define `item_template` (the
    per-card partial) and override `build_card()` to shape each card's
    dict for their template.

    Default behavior (no subclass needed): renders a key-value card for
    each object using the model's list_columns/list_fields — the first
    field becomes the card title, remaining fields render as
    label: value rows. Works on any model with zero config.

    Variants:
        CardDisplay()               — key-value layout (zero config)
        AvatarCardDisplay(...)      — avatar + title + subtitle + pill
        (custom)                    — subclass with your own item_template

    Usage:
        explorer_displays = [TableDisplay, CardDisplay]  # zero config
        explorer_displays = [TableDisplay, AvatarCardDisplay(
            title_field="name", image_field="photo")]

    Authoring new variants:
        class StatCardDisplay(CardDisplay):
            item_template = "myapp/cards/stat.html"
            def __init__(self, value_field, label_field):
                self.value_field = value_field
                self.label_field = label_field
            def build_card(self, obj, cfg, req):
                return {
                    "value": _resolve_field(obj, self.value_field),
                    "label": _resolve_field(obj, self.label_field),
                }
    """

    name = "cards"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M4 5h5v4H4V5zm7 0h5v4h-5V5zm7 0h2v4h-2V5zM4 11h5v4H4v-4z'
        'm7 0h5v4h-5v-4zm7 0h2v4h-2v-4zM4 17h5v4H4v-4zm7 0h5v4h-5v-4zm7 0h2v4h-2v-4z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/cards.html"
    item_template = "smallstack/crud/displays/cards/keyvalue.html"

    def get_context(self, queryset: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Orchestrate pagination, per-card URLs, and item-template dispatch."""
        from apps.smallstack.crud import Action

        paginate_by = crud_config.page_size_for(request)
        page_context = paginate_queryset(queryset, paginate_by, request)
        items = page_context.pop("object_list", queryset)

        has_detail = Action.DETAIL in crud_config.actions

        cards = []
        for obj in items:
            card = self.build_card(obj, crud_config, request)
            card["pk"] = obj.pk
            card["obj"] = obj
            card["detail_url"] = self._resolve_detail_url(obj, crud_config) if has_detail else None
            cards.append(card)

        return {
            "cards": cards,
            "item_template": self.item_template,
            "object_list": items,
            "paginate_by": paginate_by or 0,
            **page_context,
        }

    def build_card(self, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Build the per-card dict. Default: key-value layout using list_fields.

        Returns a dict with {"title": ..., "rows": [{"label", "value"}, ...]}.
        Subclasses typically replace this with their own shape.
        """
        from apps.smallstack.templatetags.crud_tags import _get_field_label, _get_field_value

        field_transforms = crud_config._get_effective_transforms()
        list_fields = crud_config._get_list_columns() or crud_config._get_list_fields() or []

        title = str(obj)
        rows = []
        for i, field_name in enumerate(list_fields):
            value = _get_field_value(obj, field_name, field_transforms)
            if i == 0:
                title = value or str(obj)
                continue
            label = _get_field_label(obj.__class__, field_name)
            rows.append({"label": label, "value": value})
        return {"title": title, "rows": rows}

    @staticmethod
    def _resolve_detail_url(obj: Any, crud_config: Any) -> str | None:
        from django.urls import reverse

        url_base = crud_config._get_url_base()
        namespace = getattr(crud_config, "namespace", None)
        url_name = f"{url_base}-detail"
        if namespace:
            url_name = f"{namespace}:{url_name}"
        return reverse(url_name, kwargs={"pk": obj.pk})


class AvatarCardDisplay(CardDisplay):
    """Card variant with avatar, title, subtitle, and optional pill.

    Fields can be referenced as attribute names, dotted paths
    ('user.username'), or callables (obj -> value).

    Subclass + override build_card (or get_context) to inject computed
    fields (e.g. pills whose values aren't plain model fields). Subclasses
    that only need to annotate cards can call super().get_context() and
    mutate the returned 'cards' list.

    Usage:
        displays = [
            AvatarCardDisplay(
                title_field="name",
                subtitle_field="email",
                image_field="avatar",
                pill_field="status",
            ),
        ]
    """

    item_template = "smallstack/crud/displays/cards/avatar.html"

    def __init__(
        self,
        title_field: FieldRef = None,
        subtitle_field: FieldRef = None,
        image_field: FieldRef = None,
        pill_field: FieldRef = None,
        pill_label: str | None = None,
        show_avatar: bool | None = None,
    ) -> None:
        self.title_field = title_field
        self.subtitle_field = subtitle_field
        self.image_field = image_field
        self.pill_field = pill_field
        self.pill_label = pill_label
        # Default: show avatar when an image_field is provided. Pass
        # show_avatar=True to force an initials-only avatar for models
        # without a photo (e.g. User).
        self.show_avatar = show_avatar if show_avatar is not None else (image_field is not None)

    def build_card(self, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        title_field = self.title_field or (crud_config._get_list_fields() or ["__str__"])[0]
        title = _resolve_field(obj, title_field) or str(obj)
        subtitle = _resolve_field(obj, self.subtitle_field) if self.subtitle_field else None
        pill_value = _resolve_field(obj, self.pill_field) if self.pill_field else None

        if self.show_avatar:
            image_url = _resolve_image_url(obj, self.image_field) if self.image_field else None
            initials = _derive_initials(title) if not image_url else None
        else:
            image_url = None
            initials = None

        return {
            "title": title,
            "subtitle": subtitle,
            "image_url": image_url,
            "initials": initials,
            "show_avatar": self.show_avatar,
            "pill_value": pill_value,
            "pill_label": self.pill_label,
        }


class CalendarDisplay(ListDisplay):
    """Month-grid calendar view of records with a date or datetime field.

    Each record renders as a clickable chip on its date cell. For records
    with a range (start + end), pass `end_field` to stretch the event
    across every day in the range.

    Usage:
        # Single-date events
        CalendarDisplay(date_field="due_date", title_field="title")

        # Ranged events (e.g. maintenance windows, reservations)
        CalendarDisplay(
            date_field="start",
            end_field="end",
            title_field="title",
        )

    URL navigation:
        ?display=calendar&month=YYYY-MM
        ?display=calendar&month=YYYY-MM&day=YYYY-MM-DD   # one day, expanded

    The display filters the queryset to the visible month, so very large
    datasets don't blow up. Bulk-select is disabled (doesn't fit the
    calendar cell layout).

    Volume guard — `max_per_day` (default 5):
        A busy month used to render every record as its own chip, each with a
        hover-tooltip subtree. A few thousand records meant tens of thousands of
        DOM nodes and a page that took seconds to paint (or never usefully did).
        Each cell now renders at most `max_per_day` chips followed by a
        "+N more" link that drills into a single-day panel listing that day in
        full. Counts stay exact — only the rendering is capped.

        Pass `max_per_day=None` to render every event (the old behavior).
    """

    name = "calendar"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M19 3h-1V1h-2v2H8V1H6v2H5c-1.11 0-1.99.9-1.99 2L3 19'
        "c0 1.1.89 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm0 16H5V8h14v11z"
        'M9 10H7v2h2v-2zm4 0h-2v2h2v-2zm4 0h-2v2h2v-2z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/calendar.html"
    supports_bulk = False

    def __init__(
        self,
        date_field: str,
        end_field: str | None = None,
        title_field: FieldRef = None,
        status_field: FieldRef = None,
        variant: str = "chip",
        month_param: str = "month",
        max_per_day: int | None = 5,
        day_param: str = "day",
    ) -> None:
        self.date_field = date_field
        self.end_field = end_field
        self.title_field = title_field
        self.status_field = status_field
        self.variant = variant
        self.month_param = month_param
        self.max_per_day = max_per_day
        self.day_param = day_param

    def get_context(self, queryset: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        import calendar as pycal
        from datetime import date as date_cls
        from datetime import timedelta

        from django.utils import timezone

        from apps.smallstack.crud import Action

        today = timezone.localdate()

        # Parse month from URL (?month=YYYY-MM), default to current month
        month_str = request.GET.get(self.month_param, "")
        try:
            year, month = (int(x) for x in month_str.split("-"))
            cursor = date_cls(year, month, 1)
        except (ValueError, TypeError):
            cursor = today.replace(day=1)

        _, last_day = pycal.monthrange(cursor.year, cursor.month)
        month_start = cursor
        month_end = cursor.replace(day=last_day)
        next_day_after = month_end + timedelta(days=1)

        # Filter queryset to events overlapping the visible month.
        #
        # Boundaries are coerced to the bound type each field expects — an aware
        # midnight for DateTimeFields, the plain date for DateFields — so a
        # DateTimeField is never compared against a naive datetime (see
        # _day_boundary). The two fields are resolved independently: a model may
        # pair a DateTimeField start with a DateField end.
        model = queryset.model
        start_is_dt = _is_datetime_field(model, self.date_field)
        upper_bound = _day_boundary(next_day_after, start_is_dt)
        if self.end_field:
            end_is_dt = _is_datetime_field(model, self.end_field)
            filtered = queryset.filter(
                **{f"{self.date_field}__lt": upper_bound},
                **{f"{self.end_field}__gte": _day_boundary(month_start, end_is_dt)},
            )
        else:
            filtered = queryset.filter(
                **{f"{self.date_field}__gte": _day_boundary(month_start, start_is_dt)},
                **{f"{self.date_field}__lt": upper_bound},
            )

        # The expanded single day (?day=YYYY-MM-DD), if it falls in this month.
        selected_day = None
        day_str = request.GET.get(self.day_param, "")
        if day_str:
            try:
                sel_year, sel_month, sel_dom = (int(x) for x in day_str.split("-"))
                candidate = date_cls(sel_year, sel_month, sel_dom)
            except (ValueError, TypeError):
                candidate = None
            if candidate and month_start <= candidate <= month_end:
                selected_day = candidate

        # Bucket events onto each day they touch.
        #
        # Cells hold at most `max_per_day` events; the rest are counted, not
        # materialised, so a pathological month costs a counter instead of
        # thousands of chip+tooltip subtrees. The expanded day (if any) keeps an
        # uncapped list, which is what the "+N more" drill-down renders.
        has_detail = Action.DETAIL in crud_config.actions
        events_by_day: dict[Any, list[dict[str, Any]]] = {}
        overflow_by_day: dict[Any, int] = {}
        selected_day_events: list[dict[str, Any]] = []
        for obj in filtered:
            start = _to_local_date(_resolve_field(obj, self.date_field))
            end = _to_local_date(_resolve_field(obj, self.end_field)) if self.end_field else start
            if start is None:
                continue
            if end is None:
                end = start

            title = _resolve_field(obj, self.title_field) if self.title_field else str(obj)
            detail_url = CardDisplay._resolve_detail_url(obj, crud_config) if has_detail else None
            # Raw values for the hover tooltip
            raw_start = _resolve_field(obj, self.date_field)
            raw_end = _resolve_field(obj, self.end_field) if self.end_field else None
            status = _resolve_field(obj, self.status_field) if self.status_field else None
            event = {
                "title": title,
                "detail_url": detail_url,
                "pk": obj.pk,
                "start": raw_start,
                "end": raw_end,
                "status": status,
            }

            day = max(start, month_start)
            last = min(end, month_end)
            while day <= last:
                bucket = events_by_day.setdefault(day, [])
                if self.max_per_day is None or len(bucket) < self.max_per_day:
                    bucket.append(event)
                else:
                    overflow_by_day[day] = overflow_by_day.get(day, 0) + 1
                if day == selected_day:
                    selected_day_events.append(event)
                day += timedelta(days=1)

        # Build Monday-start 7-column week grid
        first_weekday = month_start.weekday()  # 0 = Monday
        weeks = []
        current_week: list[Any] = [None] * first_weekday
        for day_num in range(1, last_day + 1):
            d = month_start.replace(day=day_num)
            current_week.append(
                {
                    "day": day_num,
                    "date": d,
                    "date_iso": d.isoformat(),
                    "is_today": d == today,
                    "is_selected": d == selected_day,
                    "events": events_by_day.get(d, []),
                    "overflow_count": overflow_by_day.get(d, 0),
                    "total_count": len(events_by_day.get(d, [])) + overflow_by_day.get(d, 0),
                }
            )
            if len(current_week) == 7:
                weeks.append(current_week)
                current_week = []
        if current_week:
            current_week.extend([None] * (7 - len(current_week)))
            weeks.append(current_week)

        prev_month = (month_start - timedelta(days=1)).replace(day=1)
        next_month_any_day = next_day_after

        return {
            "weeks": weeks,
            "weekday_headers": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
            "month_label": month_start.strftime("%B %Y"),
            "month_start": month_start,
            "month_end": month_end,
            "prev_month": f"{prev_month.year}-{prev_month.month:02d}",
            "next_month": f"{next_month_any_day.year}-{next_month_any_day.month:02d}",
            "today_month": f"{today.year}-{today.month:02d}",
            "is_current_month": month_start.year == today.year and month_start.month == today.month,
            "month_param": self.month_param,
            # Exact totals — the per-day render cap must never distort the count.
            "event_count": sum(len(v) for v in events_by_day.values()) + sum(overflow_by_day.values()),
            "variant": self.variant,
            "max_per_day": self.max_per_day,
            "day_param": self.day_param,
            "selected_day": selected_day,
            "selected_day_iso": selected_day.isoformat() if selected_day else "",
            "selected_day_label": selected_day.strftime("%A, %B %-d") if selected_day else "",
            "selected_day_events": selected_day_events,
        }


def _is_datetime_field(model: Any, path: str) -> bool:
    """True if ``path`` (an ORM lookup, possibly spanning relations) ends at a
    DateTimeField. Unresolvable paths return False, which keeps the caller on
    its previous behavior rather than guessing."""
    from django.core.exceptions import FieldDoesNotExist
    from django.db import models as dj_models

    field = None
    for part in path.split("__"):
        try:
            field = model._meta.get_field(part)
        except (FieldDoesNotExist, AttributeError):
            return False
        if field.is_relation and field.related_model is not None:
            model = field.related_model
    # DateTimeField subclasses DateField, so test the narrower type.
    return isinstance(field, dj_models.DateTimeField)


def _day_boundary(day: Any, is_datetime: bool) -> Any:
    """Coerce a calendar day into the bound type its field expects.

    A DateTimeField compared against a plain ``date`` makes Django build a NAIVE
    datetime at midnight, which under ``USE_TZ`` emits "received a naive
    datetime while time zone support is active" and is then silently coerced
    using the *default* timezone. The bucketing side uses ``localtime()`` — the
    *current* timezone — so the two halves of this display were reasoning about
    boundaries through different clocks. They coincide today (nothing activates
    a per-request timezone; the profile's timezone is applied by a template
    filter), so this removes the warning without moving any event. It also keeps
    filtering aligned with display if a timezone-activating middleware is ever
    added.

    DateFields are left as dates — that comparison is already exact.
    """
    if not is_datetime:
        return day

    from datetime import datetime, time

    from django.conf import settings
    from django.utils import timezone

    naive = datetime.combine(day, time.min)
    if not getattr(settings, "USE_TZ", False):
        return naive
    try:
        return timezone.make_aware(naive, timezone.get_current_timezone())
    except Exception:  # pragma: no cover — imaginary local midnight (DST edge)
        return day


def _to_local_date(value: Any) -> Any:
    """Coerce a date/datetime/None into a local date."""
    if value is None:
        return None
    if hasattr(value, "hour"):  # datetime
        from django.utils import timezone

        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.date()
    return value  # already a date


# ---------------------------------------------------------------------------
# Form displays
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# List accessories
# ---------------------------------------------------------------------------


class ListAccessory:
    """Renders supplementary content above the list display (stats, charts, etc.).

    Subclass this to create custom accessories. CRUDView calls render()
    with the unfiltered queryset so stats reflect totals regardless of filters.
    """

    template_name = ""

    def get_context(self, queryset: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Return template context. queryset is the UNFILTERED full set."""
        return {}

    def render(self, queryset: Any, crud_config: Any, request: HttpRequest) -> str:
        """Render this accessory to an HTML string."""
        from django.template.loader import render_to_string

        ctx = self.get_context(queryset, crud_config, request)
        return render_to_string(self.template_name, ctx, request=request)


class StatsAccessory(ListAccessory):
    """Row of stat cards above the list. Declarative config, no custom template.

    Usage:
        list_accessories = [
            StatsAccessory(stats=[
                {"label": "Total", "value": lambda qs: qs.count()},
                {"label": "Staff", "value": lambda qs: qs.filter(is_staff=True).count()},
                {"label": "Admins", "value": 0},
            ])
        ]

    Each stat dict has:
        label: Display label
        value: callable(queryset) → value, or a static string/int
        color: Optional CSS color for the value (e.g. "var(--primary)")
    """

    template_name = "smallstack/crud/accessories/stats.html"

    def __init__(self, stats: Any) -> None:
        self.stats = stats

    def get_context(self, queryset: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        items = []
        for spec in self.stats:
            value = spec["value"]
            if callable(value):
                value = value(queryset)
            items.append(
                {
                    "label": spec["label"],
                    "value": value,
                    "color": spec.get("color", ""),
                }
            )
        return {"accessory_items": items}


# ---------------------------------------------------------------------------
# Form displays
# ---------------------------------------------------------------------------


class FormDisplay:
    """Base class for form view displays.

    Subclass this to create custom form layouts (sectioned, wizard,
    multi-column, etc.). CRUDView picks the active display and calls
    get_context() to build template context, then renders template_name.
    """

    name = ""
    icon = ""
    template_name = ""
    show_palette = True

    def get_context(self, form: Any, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        """Return additional template context for rendering this form display.

        Args:
            form: The Django Form instance (bound on POST, unbound on GET)
            obj: The model instance (None for create, instance for update)
            crud_config: The CRUDView config class
            request: The HTTP request
        """
        return {}


class DefaultFormDisplay(FormDisplay):
    """Auto-generated vertical form — the current default layout."""

    name = "form"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M14 2H6c-1.1 0-1.99.9-1.99 2L4 20c0 1.1.89 2 1.99 2H18c1.1 '
        '0 2-.9 2-2V8l-6-6zm2 16H8v-2h8v2zm0-4H8v-2h8v2zm-3-5V3.5L18.5 9H13z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/form_default.html"
    show_palette = False


class SectionedFormDisplay(FormDisplay):
    """Group form fields into labeled section cards.

    Usage:
        SectionedFormDisplay(sections=[
            ("Contact Info", None, ["first_name", "last_name", "phone"]),
            ("Project", None, ["title", "description", "status"]),
        ])

    Each section is a tuple of (title, icon_html_or_None, [field_names]).
    Fields not present in the form are silently skipped. A form field no
    section names is shown in a last "More" section (a hidden one as itself):
    left off the page, it posted nothing, so its value was cleared or, when
    required, the save failed with no error shown (G4-4).
    """

    name = "sectioned"
    icon = (
        '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">'
        '<path d="M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z"/>'
        "</svg>"
    )
    template_name = "smallstack/crud/displays/form_sectioned.html"

    def __init__(self, sections: Any, columns: int = 2) -> None:
        """
        Args:
            sections: list of (title, icon_html_or_None, [field_names])
            columns: grid columns for the section layout (1 or 2)
        """
        self.sections = sections
        self.columns = columns

    def get_context(self, form: Any, obj: Any, crud_config: Any, request: HttpRequest) -> dict[str, Any]:
        sections = []
        placed: set[str] = set()
        for title, icon, field_names in self.sections:
            fields = [form[name] for name in field_names if name in form.fields]
            placed.update(name for name in field_names if name in form.fields)
            if fields:
                sections.append({"title": title, "icon": icon, "fields": fields})
        left = [form[name] for name in form.fields if name not in placed]
        hidden = [field for field in left if field.is_hidden]
        visible = [field for field in left if not field.is_hidden]
        if visible:
            sections.append({"title": "More", "icon": None, "fields": visible})
        return {"form_sections": sections, "form_columns": self.columns, "form_hidden_fields": hidden}


# ---------------------------------------------------------------------------
# Dashboard widgets
# ---------------------------------------------------------------------------


class DashboardWidget:
    """At-a-glance widget rendered on the SmallStack dashboard.

    Subclass this and override get_data() to produce the widget's content.
    For Explorer-registered models, attach widgets via:
        AdminClass.explorer_dashboard_widgets = [MyWidget()]

    For standalone widgets (no Explorer model), register via:
        from apps.smallstack import dashboard
        dashboard.register(MyWidget())

    Class attributes:
        title: Label shown above the headline.
        icon: SVG icon markup (trusted HTML).
        order: Sort order among widgets (lower = earlier).
        widget_type: The whole card's template, smallstack/widgets/<type>.html.
               "card" (the only one shipped) is the standard frame: border,
               status edge, icon, title and link.
        template_name: The card's body, rendered inside that frame in place of
               the headline and detail, with ``widget`` and ``data`` (what
               get_data returned) in its context. Empty: headline and detail.
               The title links to the widget's page across the whole card;
               links and buttons in the body open their own.
        media: Static files the body needs, {"css": [...], "js": [...]},
               loaded on every dashboard page as a card type's are.
        default_size: (columns, rows) a new card of this widget takes on a
               grid dashboard. None: 3 columns per span, 2 rows.
        span: CSS grid column span (1 = normal, 2 = wide).
        url_name: Overrides auto-resolved Explorer list URL.
        url_kwargs: kwargs for URL reversal.
        group: Optional group name for filtered views (standalone widgets only;
               Explorer widgets inherit group from ModelInfo).
        on_dashboard: Whether this widget surfaces on the main /smallstack/
               dashboard. Set False to scope a widget to its group/app/model
               page only (useful for granular widgets that would clutter the
               top-level view). Default True.
    """

    title: str = ""
    icon: str = ""
    order: int = 50
    widget_type: str = "card"
    template_name: str = ""
    media: dict[str, list[str]] | None = None
    default_size: tuple[int, int] | None = None
    span: int = 1
    url_name: str | None = None
    url_kwargs: dict | None = None
    group: str | None = None
    on_dashboard: bool = True

    def visible_to(self, user: Any) -> bool:
        """Whether ``user`` sees this widget (asked when a caller passes the
        user, as the dashboards do). Default: everyone the page admits.
        Override for a widget whose numbers need a permission to read."""
        return True

    def get_data(self, model_class: type | None = None) -> dict:
        """Return widget data. Shape depends on widget_type.

        For widget_type="card", the template reads:
            {"headline": str, "detail": str, "status"?: str}

        A widget with its own ``template_name`` reads whatever it returns
        here, but should still return a ``headline``: it's the widget's one
        number for colour rules, the API and dashboard snapshots.

        Any additional keys are passed through to the API (GET
        /api/dashboard/widgets/) but ignored by the standard card.
        This lets you surface richer, machine-readable data to API
        consumers (raw counts, timestamps, trends, thresholds, etc.)
        without affecting the card UI.

        Example:
            return {
                "headline": "42 requests",
                "detail": "in last 24h",
                # Extras — API only:
                "extra": {
                    "total": 42,
                    "window_hours": 24,
                    "by_status": {"2xx": 38, "4xx": 3, "5xx": 1},
                },
            }

        If the extras are expensive to compute, override
        get_api_extras() instead — it's only called for API responses.

        Args:
            model_class: For Explorer widgets, the Django model class the
                         widget is attached to. None for standalone widgets.
        """
        raise NotImplementedError

    def get_rows(self, model_class: type | None = None) -> list[dict] | None:
        """The rows behind the card, as a table, for a dashboard card's
        **Download data** (CSV) and an agent's ``dashboard_snapshot``: one dict
        per row, its keys the column headings in order::

            return [{"Rank": 1, "Player": "Jared Goff", "Team": "DET", "TDs": 31}, ...]

        Optional. A widget that doesn't override it has no download (its
        headline isn't a table). Accepts ``user=`` like :meth:`get_data`, to
        return only what the viewer may see; values should be text, numbers,
        dates or ``None``.
        """
        return None

    def get_api_extras(self, model_class: type | None = None) -> dict | None:
        """Return additional API-only data, merged into the serialized
        widget's "data" field. Called only when serializing for the API,
        not when rendering HTML.

        Override this when the extra data is expensive to compute and
        you don't want it slowing down page renders. Accepts ``user=`` like
        :meth:`get_data`, so a count can be the viewer's own.
        """
        return None


def widget_data(widget: "DashboardWidget", user: Any = None, model_class: type | None = None) -> dict:
    """``widget.get_data()``, passing ``user=`` (the viewer) to a widget whose
    ``get_data`` accepts it, so a count can be the viewer's own (the Approvals
    card counts only the requests its viewer may see, eval 45 G5-1)."""
    import inspect

    kwargs: dict[str, Any] = {}
    if model_class is not None:
        kwargs["model_class"] = model_class
    try:
        if "user" in inspect.signature(widget.get_data).parameters:
            kwargs["user"] = user
    except (TypeError, ValueError):
        pass
    return widget.get_data(**kwargs)


def widget_api_extras(widget: "DashboardWidget", user: Any = None, model_class: type | None = None) -> dict | None:
    """``widget.get_api_extras()``, passing ``user=`` as :func:`widget_data` does."""
    import inspect

    kwargs: dict[str, Any] = {"model_class": model_class}
    try:
        if "user" in inspect.signature(widget.get_api_extras).parameters:
            kwargs["user"] = user
    except (TypeError, ValueError):
        pass
    return widget.get_api_extras(**kwargs)


def widget_has_rows(widget: "DashboardWidget") -> bool:
    """Whether *widget* supplies rows (overrides :meth:`DashboardWidget.get_rows`),
    told without running its query, so a card's menu stays cheap to build."""
    method = getattr(type(widget), "get_rows", None)
    return method is not None and method is not DashboardWidget.get_rows


def widget_rows(widget: "DashboardWidget", user: Any = None, model_class: type | None = None) -> list[dict] | None:
    """``widget.get_rows()``, passing ``user=`` and ``model_class=`` as
    :func:`widget_data` does. None for a widget without rows; a value that
    isn't a list of dicts is refused (``TypeError``) rather than half-written."""
    if not widget_has_rows(widget):
        return None
    import inspect

    kwargs: dict[str, Any] = {}
    if model_class is not None:
        kwargs["model_class"] = model_class
    try:
        if "user" in inspect.signature(widget.get_rows).parameters:
            kwargs["user"] = user
    except (TypeError, ValueError):
        pass
    rows = widget.get_rows(**kwargs)
    if rows is None:
        return None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise TypeError(f"{type(widget).__name__}.get_rows() must return a list of dicts")
    return rows


def widget_size(widget: "DashboardWidget") -> tuple[int, int]:
    """(columns, rows) a new grid card of *widget* takes: its ``default_size``
    held to the grid (1-12 each), else 3 columns per ``span`` by 2 rows."""
    size = getattr(widget, "default_size", None)
    if size:
        try:
            w, h = (int(v) for v in size)
            return max(1, min(12, w)), max(1, min(12, h))
        except (TypeError, ValueError):
            pass
    return min(12, 3 * max(1, int(getattr(widget, "span", 1) or 1))), 2


def render_widget_body(ctx: dict[str, Any], request: HttpRequest | None = None) -> str:
    """The body a widget brings (``template_name``), rendered with ``widget``,
    ``data`` and the card's ``ctx``; ``""`` for a widget without one. A body
    that fails to render says so in the card instead of breaking the page."""
    import logging

    from django.template.loader import render_to_string
    from django.utils.html import format_html

    widget = ctx.get("widget")
    name = getattr(widget, "template_name", "")
    if not name:
        return ""
    try:
        return render_to_string(name, {"widget": widget, "data": ctx.get("data") or {}, "ctx": ctx}, request=request)
    except Exception:  # noqa: BLE001 — one widget's template never takes the page down
        logging.getLogger(__name__).warning("dashboard widget body %s failed", name, exc_info=True)
        return format_html('<div class="widget-detail">{}</div>', "This widget failed to load.")
