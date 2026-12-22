"""Django system checks for access declarations (``manage.py check``), so a
typo in a declaration fails CI rather than only logging (T2-8)."""

from __future__ import annotations

import logging
from typing import Any

from django.core.checks import CheckMessage, Error, Info, Tags, Warning, register

logger = logging.getLogger(__name__)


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
def check_declared_group_matches(app_configs: Any = None, **kwargs: Any) -> list[Warning]:
    """A declared group no group carries exactly, which several existing groups
    match equally well (G1-3, ``access.W003``), or which existing groups only
    look like (G3-1, ``access.W004``): the sync adopts none of them and makes
    no group, so the declared permissions reach nobody until a person renames
    one. Skipped before the tables exist."""
    from django.db import DatabaseError

    from .registry import declared_group_candidates, declared_groups

    out: list[Warning] = []
    try:
        for spec in declared_groups():
            how, candidates = declared_group_candidates(spec.name)
            names = ", ".join(repr(g.name) for g in candidates)
            if how == "lookalike":
                out.append(
                    Warning(
                        f"Group {spec.name!r} is declared, but existing group{'s' if len(candidates) > 1 else ''} "
                        f"{names} only look{'' if len(candidates) > 1 else 's'} like it (other letters drawn "
                        "alike). The group sync adopts none of them and doesn't make the declared group, whose "
                        "name would collide.",
                        hint="Rename the existing group (on the Access pages or with `manage.py access group "
                        "rename`), or the declaration in groups.py, then run `manage.py migrate`. To keep the "
                        "existing group as the declared one, rename it to the declared name first.",
                        id="access.W004",
                    )
                )
            elif len(candidates) > 1:
                out.append(
                    Warning(
                        f"Group {spec.name!r} is declared, but {len(candidates)} existing groups match it "
                        f"(ignoring case): {names}. "
                        "The group sync adopts none of them.",
                        hint="Rename all but the group the declaration means (on the Access pages or with "
                        "`manage.py access group rename`), then run `manage.py migrate`.",
                        id="access.W003",
                    )
                )
    except DatabaseError:  # not migrated yet
        return []
    return out


# --- View as: middleware order (eval 48 T1-6) ----------------------------------------

_VIEW_AS = "apps.access.view_as.ViewAsMiddleware"
_VIEW_AS_READ_ONLY = "apps.access.view_as.ViewAsReadOnlyMiddleware"
#: Middleware SmallStack ships that sets ``request.user``: each must run before
#: ViewAsMiddleware, or it puts the admin back on a request the bar says is a view.
VIEW_AS_USER_SETTERS = (
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.access.providers.proxy.TrustedProxyMiddleware",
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
        if not getattr(settings, "SMALLSTACK_VIEW_AS_ENABLED", True):
            return []  # the project left View as out, and turned it off
        # On (the default) with neither middleware: a MIDDLEWARE list that
        # predates View as. Starts are refused until it's fixed (G3-2).
        return [
            Warning(
                "SMALLSTACK_VIEW_AS_ENABLED is on but neither ViewAsMiddleware nor ViewAsReadOnlyMiddleware is "
                "installed: View as is refused and its button hidden.",
                hint=f"Add {_VIEW_AS} after AuthenticationMiddleware (and TrustedProxyMiddleware) and before "
                f"ActorMiddleware, and {_VIEW_AS_READ_ONLY} after ActivityMiddleware; "
                "or set SMALLSTACK_VIEW_AS_ENABLED=False.",
                id="access.W103",
            )
        ]
    out: list[Warning] = []
    order = "AuthenticationMiddleware, TrustedProxyMiddleware (if used), ViewAsMiddleware, ActorMiddleware"
    if _VIEW_AS not in mw:
        out.append(
            Warning(
                "ViewAsReadOnlyMiddleware is installed without ViewAsMiddleware: View as can't swap the account, "
                "so a start is refused.",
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
                "ViewAsMiddleware is installed without ViewAsReadOnlyMiddleware: a view would not be read-only, "
                "so a start is refused.",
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


@register(Tags.compatibility)
def check_directory_role_collisions(app_configs: Any = None, **kwargs: Any) -> list[Error]:
    """A directory role value that means two groups declared in code (one's
    ``directory_role``, another's ``accepts=`` alias or overlay), checked once
    everything is registered, whatever the import order (T2-1). The sign-in
    refuses such a value until it's fixed.

    Roles set on the Access pages (database rows) are folded in too, so a page
    role that a later code alias or role claims is reported (G2-3). Checks run
    before ``migrate``, so when the table can't be read yet those are skipped
    (logged at debug) and the code's own collisions are still reported."""
    from . import directory
    from .registry import role_collisions

    try:
        page_claims = directory.page_role_claims()
    except Exception as exc:  # noqa: BLE001 — no table yet (pre-migrate), no database in this process
        logger.debug("access.E001: skipped the roles set on the Access page (%s)", exc)
        page_claims = []
    seen: dict[str, tuple[list[str], list[tuple[str, str]]]] = {}
    for value, owners in sorted(role_collisions(page_claims).items()):
        seen.setdefault(value.casefold(), ([], owners))[0].append(value)  # one error per role, every spelling
    return [
        Error(
            f"directory role {' / '.join(repr(v) for v in spellings)} means more than one group"
            + (" (role keys are matched ignoring case)" if len(spellings) > 1 else "")
            + ": "
            + ", ".join(f"{group!r} ({how})" for group, how in owners)
            + ". A sign-in sending it is refused.",
            hint="Give each group its own directory_role, and drop the value from the other's accepts=.",
            id="access.E001",
        )
        for spellings, owners in seen.values()
    ]


PROXY_MIDDLEWARE = "apps.access.providers.proxy.TrustedProxyMiddleware"
AUTH_MIDDLEWARE = "django.contrib.auth.middleware.AuthenticationMiddleware"


@register(Tags.security)
def check_trusted_proxy(app_configs: Any = None, **kwargs: Any) -> list[CheckMessage]:
    """``SMALLSTACK_DIRECTORY_PROXY_TRUSTED``, a principal reader and
    ``TrustedProxyMiddleware`` only work together: any one alone is inert or
    broken. And the middleware must come directly after
    ``AuthenticationMiddleware`` (it replaces ``request.user``), before
    ``ViewAsMiddleware`` and anything else that reads or swaps the user."""
    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured

    from .providers.proxy import load_reader

    middleware = list(getattr(settings, "MIDDLEWARE", []) or [])
    trusted = bool(getattr(settings, "SMALLSTACK_DIRECTORY_PROXY_TRUSTED", False))
    out: list[CheckMessage] = []
    if trusted:
        reader = str(getattr(settings, "SMALLSTACK_DIRECTORY_PRINCIPAL_READER", "") or "").strip()
        if not reader:
            out.append(
                Error(
                    "SMALLSTACK_DIRECTORY_PROXY_TRUSTED is on but SMALLSTACK_DIRECTORY_PRINCIPAL_READER names no "
                    "reader: every request would fail.",
                    hint="Set it to a preset (apps.access.providers.easyauth.read_principal, "
                    "apps.access.providers.headers.read_principal) or your own request -> Principal | None.",
                    id="access.E002",
                )
            )
        else:
            try:
                load_reader(reader)
            except ImproperlyConfigured as exc:
                out.append(
                    Error(str(exc), hint="Use the dotted path to a callable taking the request.", id="access.E003")
                )
        if PROXY_MIDDLEWARE not in middleware:
            out.append(
                Warning(
                    "SMALLSTACK_DIRECTORY_PROXY_TRUSTED is on but TrustedProxyMiddleware isn't installed: nobody is "
                    "signed in from the proxy's headers.",
                    hint=f"Add {PROXY_MIDDLEWARE!r} to MIDDLEWARE directly after {AUTH_MIDDLEWARE!r}, "
                    "or turn the setting off.",
                    id="access.W010",
                )
            )
    if PROXY_MIDDLEWARE in middleware:
        at = middleware.index(PROXY_MIDDLEWARE)
        if AUTH_MIDDLEWARE not in middleware or middleware.index(AUTH_MIDDLEWARE) != at - 1:
            out.append(
                Warning(
                    "TrustedProxyMiddleware must come directly after AuthenticationMiddleware (and before "
                    "ViewAsMiddleware), or the session's user is used before the principal replaces it.",
                    hint=f"Move {PROXY_MIDDLEWARE!r} to directly after {AUTH_MIDDLEWARE!r}.",
                    id="access.W011",
                )
            )
        if not trusted:
            out.append(
                Info(
                    "TrustedProxyMiddleware is installed but SMALLSTACK_DIRECTORY_PROXY_TRUSTED is off: the proxy's "
                    "headers are ignored and nobody is signed in from them.",
                    hint="Set SMALLSTACK_DIRECTORY_PROXY_TRUSTED=True only where the proxy fronts every request.",
                    id="access.I010",
                )
            )
    return out


@register(Tags.compatibility)
def check_declared_roles_applied(app_configs: Any = None, **kwargs: Any) -> list[Warning]:
    """A declared ``directory_role`` the database doesn't carry: the group sync
    after ``migrate`` failed (it logs and carries on, so ``migrate`` still
    exits 0) or hasn't run, and the directory fills the wrong group or none."""
    from django.db import DatabaseError

    from .models import ManagedGroup
    from .registry import declared_groups

    wanted = {spec.name: spec.directory_role for spec in declared_groups() if spec.directory_role}
    if not wanted:
        return []
    try:
        stored = dict(
            ManagedGroup.objects.filter(group__name__in=wanted).values_list("group__name", "directory_role")
        )
    except DatabaseError:  # not migrated yet
        return []
    return [
        Warning(
            f"Group {name!r} is declared with directory role {role!r}, but the database has "
            f"{stored.get(name) or 'none'!r}: the group sync, which runs after migrate, hasn't applied it.",
            hint="Run `manage.py migrate`. If this stays, a group set on the Access pages may hold the role "
            "(access.E001): settle that clash; else read migrate's 'access: group sync after migrate failed' line.",
            id="access.W002",
        )
        for name, role in sorted(wanted.items())
        if stored.get(name) != role
    ]
