"""Django system checks for access declarations (``manage.py check``), so a
typo in a declaration fails CI rather than only logging (T2-8)."""

from __future__ import annotations

from typing import Any

from django.core.checks import Tags, Warning, register


@register(Tags.compatibility)
def check_directory_role_overlays(app_configs: Any = None, **kwargs: Any) -> list[Warning]:
    """``map_directory_role`` naming a group no ``register_group`` declares:
    the role reaches nobody and the manifest omits it."""
    from .registry import unmatched_overlays

    return [
        Warning(
            f"map_directory_role({name!r}, ...) names a group no register_group() declares; "
            "the directory role reaches nobody.",
            hint="Use the exact declared group name (see `manage.py access groups`).",
            id="access.W001",
        )
        for name in unmatched_overlays()
    ]


# --- View as: middleware order (eval 48 T1-6) ----------------------------------------

_VIEW_AS = "apps.access.view_as.ViewAsMiddleware"
_VIEW_AS_READ_ONLY = "apps.access.view_as.ViewAsReadOnlyMiddleware"
#: Middleware SmallStack ships that sets ``request.user``: each must run before
#: ViewAsMiddleware, or it puts the admin back on a request the bar says is a view.
VIEW_AS_USER_SETTERS = (
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.access.providers.easyauth.EasyAuthMiddleware",
)


@register(Tags.security)
def check_view_as_middleware(app_configs: Any = None, **kwargs: Any) -> list[Warning]:
    """View as needs ViewAsMiddleware after every middleware that sets
    ``request.user`` and before ActorMiddleware, and ViewAsReadOnlyMiddleware
    after it and after ActivityMiddleware (so the request log row survives the
    rollback)."""
    from django.conf import settings

    mw = list(getattr(settings, "MIDDLEWARE", []))
    if _VIEW_AS not in mw and _VIEW_AS_READ_ONLY not in mw:
        return []  # the project left View as out
    out: list[Warning] = []
    order = "AuthenticationMiddleware, EasyAuthMiddleware (if used), ViewAsMiddleware, ActorMiddleware"
    if _VIEW_AS not in mw:
        out.append(
            Warning(
                "ViewAsReadOnlyMiddleware is installed without ViewAsMiddleware: View as can't swap the account.",
                hint=f"Add {_VIEW_AS} to MIDDLEWARE in this order: {order}.",
                id="access.W101",
            )
        )
        return out
    at = mw.index(_VIEW_AS)
    late = [name.rsplit(".", 1)[-1] for name in VIEW_AS_USER_SETTERS if name in mw and mw.index(name) > at]
    if "django.contrib.auth.middleware.AuthenticationMiddleware" not in mw:
        late.append("AuthenticationMiddleware (missing)")
    actor = "apps.access.context.ActorMiddleware"
    if actor in mw and mw.index(actor) < at:
        late.append("ActorMiddleware (must come after it)")
    if late:
        out.append(
            Warning(
                "ViewAsMiddleware is out of order: " + ", ".join(late) + ". A middleware that sets request.user "
                "after it puts the admin back on a request the bar says is a view.",
                hint=f"Order MIDDLEWARE: {order}.",
                id="access.W101",
            )
        )
    activity = "apps.activity.middleware.ActivityMiddleware"
    if _VIEW_AS_READ_ONLY not in mw:
        out.append(
            Warning(
                "ViewAsMiddleware is installed without ViewAsReadOnlyMiddleware: a view is not read-only.",
                hint=f"Add {_VIEW_AS_READ_ONLY} after ActivityMiddleware.",
                id="access.W102",
            )
        )
    elif mw.index(_VIEW_AS_READ_ONLY) < at or (activity in mw and mw.index(_VIEW_AS_READ_ONLY) < mw.index(activity)):
        out.append(
            Warning(
                "ViewAsReadOnlyMiddleware must come after ViewAsMiddleware and ActivityMiddleware "
                "(before it, the request log row is rolled back with the view's request).",
                hint=f"Move {_VIEW_AS_READ_ONLY} after ActivityMiddleware.",
                id="access.W102",
            )
        )
    return out
