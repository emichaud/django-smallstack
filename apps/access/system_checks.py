"""Django system checks for access declarations (``manage.py check``), so a
typo in a declaration fails CI rather than only logging (T2-8)."""

from __future__ import annotations

from typing import Any

from django.core.checks import CheckMessage, Error, Info, Tags, Warning, register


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


@register(Tags.compatibility)
def check_directory_role_collisions(app_configs: Any = None, **kwargs: Any) -> list[Error]:
    """A directory role value that means two groups declared in code (one's
    ``directory_role``, another's ``accepts=`` alias or overlay), checked once
    everything is registered, whatever the import order (T2-1). The sign-in
    refuses such a value until it's fixed."""
    from .registry import role_collisions

    return [
        Error(
            f"directory role {value!r} means more than one group: "
            + ", ".join(f"{group!r} ({how})" for group, how in owners)
            + ". A sign-in sending it is refused.",
            hint="Give each group its own directory_role, and drop the value from the other's accepts=.",
            id="access.E001",
        )
        for value, owners in sorted(role_collisions().items())
    ]


EASYAUTH_MIDDLEWARE = "apps.access.providers.easyauth.EasyAuthMiddleware"
AUTH_MIDDLEWARE = "django.contrib.auth.middleware.AuthenticationMiddleware"


@register(Tags.security)
def check_easyauth_middleware(app_configs: Any = None, **kwargs: Any) -> list[CheckMessage]:
    """``SMALLSTACK_EASYAUTH_TRUSTED`` and ``EasyAuthMiddleware`` only work
    together: either alone is silently inert (T2-5). And the middleware must
    come directly after ``AuthenticationMiddleware`` (it replaces
    ``request.user``), before anything that reads or swaps the user."""
    from django.conf import settings

    middleware = list(getattr(settings, "MIDDLEWARE", []) or [])
    trusted = bool(getattr(settings, "SMALLSTACK_EASYAUTH_TRUSTED", False))
    out: list[CheckMessage] = []
    if trusted and EASYAUTH_MIDDLEWARE not in middleware:
        out.append(
            Warning(
                "SMALLSTACK_EASYAUTH_TRUSTED is on but EasyAuthMiddleware isn't installed: nobody is signed in "
                "from the Easy Auth headers.",
                hint=f"Add {EASYAUTH_MIDDLEWARE!r} to MIDDLEWARE directly after {AUTH_MIDDLEWARE!r}, "
                "or turn the setting off.",
                id="access.W010",
            )
        )
    if EASYAUTH_MIDDLEWARE in middleware:
        at = middleware.index(EASYAUTH_MIDDLEWARE)
        if AUTH_MIDDLEWARE not in middleware or middleware.index(AUTH_MIDDLEWARE) != at - 1:
            out.append(
                Warning(
                    "EasyAuthMiddleware must come directly after AuthenticationMiddleware (and before "
                    "ViewAsMiddleware), or the session's user is used before the principal replaces it.",
                    hint=f"Move {EASYAUTH_MIDDLEWARE!r} to directly after {AUTH_MIDDLEWARE!r}.",
                    id="access.W011",
                )
            )
        if not trusted:
            out.append(
                Info(
                    "EasyAuthMiddleware is installed but SMALLSTACK_EASYAUTH_TRUSTED is off: the headers are "
                    "ignored and nobody is signed in from them.",
                    hint="Set SMALLSTACK_EASYAUTH_TRUSTED=True only where Easy Auth fronts every request.",
                    id="access.I010",
                )
            )
    return out
