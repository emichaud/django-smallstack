"""Reusable pagination utilities for SmallStack."""

from typing import Any

from django.core.paginator import Page, Paginator
from django.db.models import F, OrderBy, QuerySet
from django.http import HttpRequest

#: The "Rows per page" choices SmallStack's lists offer (``?per_page=``); the
#: first is the default. ``CRUDView.page_sizes`` and the dataset browser use it.
PAGE_SIZE_CHOICES: tuple[int, ...] = (15, 25, 50, 100)


def page_size_from(request: HttpRequest, choices: tuple[int, ...], param: str = "per_page") -> int:
    """The page size *request* asks for (``?per_page=``) when it is one of
    *choices*; otherwise the first choice. Never trusts a free-form number."""
    try:
        value = int(request.GET.get(param, ""))
    except (TypeError, ValueError):
        return choices[0]
    return value if value in choices else choices[0]


def _term_name(term: Any) -> tuple[str | None, bool]:
    """``(field name, descending)`` of one ``order_by`` term, or ``(None, False)``
    when it isn't a plain column reference (an expression, ``?``)."""
    if isinstance(term, str):
        return term.lstrip("-") or None, term.startswith("-")
    if isinstance(term, OrderBy) and isinstance(term.expression, F):
        return getattr(term.expression, "name", None), bool(term.descending)
    if isinstance(term, F):
        return getattr(term, "name", None), False
    return None, False


def total_order(qs: Any) -> Any:
    """*qs* with an ordering that no two rows tie on, so LIMIT/OFFSET pages are
    disjoint and cover every row exactly once.

    An order with ties (``Meta.ordering = ["name"]``, ``?ordering=status``) is
    only a partial order: Postgres is free to return tied rows in a different
    order for each page's query, so paging repeats some rows and never shows
    others (SQLite happens to keep them stable, which hid it). The primary key
    goes last as the tiebreaker, in the first term's direction (newest-first
    lists stay newest-first among ties).

    A ``.values()`` queryset that groups or is DISTINCT has no pk to add (adding
    one would change the grouping), so its own selected columns break the tie
    instead: each output row is unique over them. Anything that isn't a plain
    queryset (a list, a union, an already-sliced or randomly ordered queryset)
    comes back unchanged.
    """
    if not isinstance(qs, QuerySet):
        return qs
    query = qs.query
    if query.combinator or query.is_sliced:
        return qs
    grouped = query.group_by is not None
    if query.order_by:
        terms = list(query.order_by)
    elif query.default_ordering and qs.model._meta.ordering and not grouped:
        # Django leaves Meta.ordering out of a GROUP BY query: spelling it out
        # here would add its columns to the grouping and split the groups.
        terms = list(qs.model._meta.ordering)
    else:
        terms = []
    if query.extra_order_by or "?" in terms:
        return qs
    names = set()
    descending = False
    for i, term in enumerate(terms):
        name, desc = _term_name(term)
        if i == 0:
            descending = desc
        if name:
            names.add(name)
    fields = list(getattr(qs, "_fields", None) or ())  # the .values() names, annotations included
    if fields and (grouped or query.distinct):
        selected = fields + ([a for a in query.annotation_select if a not in fields] if query.distinct else [])
        missing = [c for c in selected if c not in names]
        if not missing:
            return qs
        return qs.order_by(*terms, *missing)
    pk = qs.model._meta.pk
    # A relational pk (a OneToOneField(primary_key=True)) ordered by its *name*
    # follows the related model's Meta.ordering, not the column, so it doesn't
    # break ties: only "pk" or the attname ("parent_id") does.
    pk_names = {"pk", pk.attname} if pk.is_relation else {"pk", pk.name, pk.attname}
    if names & pk_names:
        return qs
    return qs.order_by(*terms, "-pk" if descending else "pk")


class TotalOrderPaginator(Paginator):
    """A ``Paginator`` that pages a queryset in :func:`total_order`, so no row
    repeats or goes missing between pages on Postgres. Set it as a ``ListView``'s
    ``paginator_class``; :func:`paginate_queryset` uses it already."""

    def __init__(self, object_list: Any, *args: Any, **kwargs: Any) -> None:
        super().__init__(total_order(object_list), *args, **kwargs)


def attach_display_helpers(page_obj: Page) -> Page:
    """Attach SmallStack's four list-pagination display attributes to a Page.

    Every HTML list-render path — :func:`paginate_queryset` here, the CRUDView
    display protocol (``displays.paginate_queryset``), and the legacy CRUD table
    path (``crud.py``) — needs the same four attributes so templates render
    identical pager controls. Centralizing the attachment keeps them from
    drifting apart: the June-2026 ``page_range_display`` regression happened when
    one path attached only three of the four.

        - showing_start: 1-based index of the first item on the page
        - showing_end: 1-based index of the last item on the page
        - total_count: total number of items across all pages
        - page_range_display: elided page range, materialized as a list so it can
          be iterated more than once (``get_elided_page_range`` yields a one-shot
          generator that silently empties on second iteration)
    """
    paginator = page_obj.paginator
    # Dynamic display attributes read by the pager templates — setattr keeps the
    # type checker happy without subclassing Page.
    setattr(page_obj, "showing_start", page_obj.start_index())
    setattr(page_obj, "showing_end", page_obj.end_index())
    setattr(page_obj, "total_count", paginator.count)
    setattr(
        page_obj,
        "page_range_display",
        list(paginator.get_elided_page_range(page_obj.number, on_each_side=2, on_ends=1)),
    )
    return page_obj


def paginate_queryset(queryset: Any, request: HttpRequest, page_size: int = 20, page_param: str = "page") -> Page:
    """Paginate a queryset and return a Page object with display helpers.

    Works with regular querysets and .values().annotate() aggregations.
    Attaches the four SmallStack display attributes via
    :func:`attach_display_helpers`.
    """
    paginator = TotalOrderPaginator(queryset, page_size)
    page_number = request.GET.get(page_param, 1)

    try:
        page_number = int(page_number)
    except (TypeError, ValueError):
        page_number = 1

    if page_number < 1:
        page_number = 1
    elif page_number > paginator.num_pages:
        page_number = paginator.num_pages

    return attach_display_helpers(paginator.get_page(page_number))


class PaginationMixin:
    """CBV mixin providing a paginate() helper method."""

    request: HttpRequest  # supplied by the View this mixin is combined with
    page_size = 20

    def paginate(self, queryset: Any, page_size: int | None = None) -> Page:
        return paginate_queryset(queryset, self.request, page_size=page_size or self.page_size)
