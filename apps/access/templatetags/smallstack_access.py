"""Small helpers for the Access templates, and ``group_has_perm`` for any template."""

from __future__ import annotations

from typing import Any

from django import template

register = template.Library()


@register.filter
def group_has_perm(user: Any, perm: str) -> bool:
    """``{% if request.user|group_has_perm:"hr.view_org_chart" %}``: whether one
    of the account's groups grants it, superuser or not (see
    :mod:`apps.access.permissions`). A malformed value is ``False``: a page
    shows less, not more."""
    from apps.access.permissions import group_has_perm as check

    try:
        return check(user, perm)
    except ValueError:
        return False


@register.filter
def get_item(mapping: Any, key: Any) -> Any:
    """``{{ row|get_item:column }}``: a dict value by a key held in a variable
    (an evidence sheet's rows are dicts keyed by its column names)."""
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter
def column_label(key: Any) -> str:
    """``last_granted_by`` → ``last granted by``: an evidence column's key as
    a heading (the CSV keeps the key)."""
    return str(key).replace("_", " ")


@register.filter
def is_long(value: Any) -> bool:
    """Whether a cell's text should wrap (a note, a joined list) rather than
    keep its line; short values and timestamps stay on one line."""
    return len(str(value or "")) > 40


@register.simple_tag(takes_context=True)
def can_view_as(context: template.Context, target: Any) -> bool:
    """``{% can_view_as target as allowed %}``: whether the signed-in user may
    view the site as *target* (``apps.access.view_as.refusal``)."""
    from ..view_as import refusal

    request = context.get("request")
    return request is not None and target is not None and not refusal(request.user, target)
