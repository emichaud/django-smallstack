"""Permissions meant for named people, which a superuser doesn't hold by default.

``user.has_perm`` is always true for a superuser, so a permission meant for
named people (who sees the org chart, a private page, a salary column) can't
be granted through a group while still leaving the administrators out.
:func:`group_has_perm` asks only the account's groups::

    from apps.access.permissions import group_has_perm

    class OrgChartCRUDView(CRUDView):
        required_permission = staticmethod(lambda request: group_has_perm(request.user, "hr.view_org_chart"))

    {% load smallstack_access %}
    {% if request.user|group_has_perm:"hr.view_org_chart" %}…{% endif %}

Use it only for that case. Everywhere else ``has_perm`` is the check, and a
superuser passing it is the point of break-glass.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.models import Permission

from apps.smallstack.token_groups import limit_of

#: Where the account's group permissions are cached, like Django's own
#: ``_group_perm_cache``: once per user object, so once per request.
_CACHE = "_access_group_only_perms"


def group_has_perm(user: Any, perm: str) -> bool:
    """Whether one of ``user``'s groups grants ``perm`` (``app_label.codename``).

    The superuser flag and permissions granted directly on the account don't
    count: membership of a group is the named list, and the one the access
    review attests. An inactive or anonymous account holds nothing. Raises
    ``ValueError`` for a value that isn't ``app_label.codename``.
    """
    app_label, _, codename = (perm or "").strip().partition(".")
    if not app_label or not codename:
        raise ValueError(f"group_has_perm needs 'app_label.codename', not {perm!r}.")
    if user is None or not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return False
    limit = limit_of(user)  # acting through a group-limited API token
    if limit is not None:
        return f"{app_label}.{codename}" in limit.member_permissions
    cached: set[str] | None = getattr(user, _CACHE, None)
    if cached is None:
        cached = {
            f"{a}.{c}"
            for a, c in Permission.objects.filter(group__user=user).values_list("content_type__app_label", "codename")
        }
        setattr(user, _CACHE, cached)
    return f"{app_label}.{codename}" in cached
