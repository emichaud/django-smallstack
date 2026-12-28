"""Group-limited API tokens: a token that carries some of its owner's groups.

An ordinary token acts as its owner, with everything the owner may do. A token
minted with groups (``APIToken.group_limited``) holds only::

    the permissions those groups grant  ∩  what its owner holds right now

and, on top, nothing the token's ``access_level`` forbids (``readonly``).

How it holds on every surface:

* :func:`apply` puts the limit on the token's *user instance* (never the
  database row). :class:`TokenLimitedUserMixin`, on the User model, answers
  ``has_perm`` and its relatives from it, and the instance stops being a
  superuser for as long as it carries the limit.
* Being staff opens a lot that asks for no permission. So a limited token is
  **refused wherever nothing asks for one**: ``APIToken.authenticate`` refuses
  it unless the caller passes ``allow_group_limited=True``,
  ``authenticate_api_request`` unless it passes ``checks_permissions=True``,
  ``@api_view`` and ``@tool`` unless they declare ``permission=`` (asked of
  every caller) or ``limited_gate=`` (asked of limited tokens only). CRUDView
  REST routes and MCP tools ask for the model's ``view`` / ``add`` /
  ``change`` / ``delete`` permission, whether or not the view sets
  ``model_permissions``.

``group_limited`` is a column of its own, not "has any groups": when the last
group is deleted, the token can do nothing, rather than everything.

Not to be confused with ``apps.smallstack.scopes``, which decides which *rows*
of separate customers' data a person sees.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Union

from django.contrib.auth import get_permission_codename

if TYPE_CHECKING:
    from django.contrib.auth.models import Group, Permission, PermissionsMixin
    from django.db.models import Model

    from .models import APIToken

    _UserBase = PermissionsMixin
else:
    _UserBase = object

logger = logging.getLogger(__name__)

#: Said wherever a limited token meets code that asks for no permission.
UNDECLARED = (
    "This token is limited to groups, and nothing here says which permission it needs, so it can't be used here."
)


#: Said when the project's User model can't carry a limit (T4-3).
NO_MIXIN = (
    "This project's User model doesn't include TokenLimitedUserMixin, so a token can't be limited to groups "
    "(it would be refused everywhere). "
    "Add apps.smallstack.token_groups.TokenLimitedUserMixin as the model's first base."
)


#: What a ``limited_gate=`` takes: ``(user) -> bool``.
UserGate = Callable[[Any], bool]
#: The same, or one per HTTP method (``{"GET": …, "POST": …}``) for a REST view.
#: A method the mapping leaves out refuses limited tokens.
LimitedGate = Union[UserGate, Mapping[str, UserGate]]


@dataclass(frozen=True)
class TokenLimit:
    """What a limited token's user instance is held to."""

    #: Everything the token's usable groups grant (``app_label.codename``).
    permissions: frozenset[str]
    #: The same, from only the groups the owner is a member of. Differs for a
    #: superuser, whose token may carry a group they aren't in; it is what
    #: ``group_has_perm`` (which a superuser doesn't pass by default) asks.
    member_permissions: frozenset[str]
    #: Names of the token's groups the owner is a member of.
    member_groups: frozenset[str]


class TokenLimitedUserMixin(_UserBase):
    """Holds a user *instance* to a token's groups. First base of the User
    model, ahead of ``PermissionsMixin``; without a limit it changes nothing.

    ``is_superuser`` reads False on a limited instance, so code that asks the
    flag directly is narrowed too. The row keeps its real value: ``save()``
    writes that one."""

    _token_limit: TokenLimit | None = None
    _token_owner_is_superuser: bool = False
    if TYPE_CHECKING:
        is_active: Any  # a field on the User model

    def limit_to_token(self, limit: TokenLimit) -> None:
        if self._token_limit is None:
            self._token_owner_is_superuser = self.is_superuser
        self._token_limit = limit
        self.is_superuser = False

    # --- permission questions -------------------------------------------------

    def has_perm(self, perm: str, obj: Any = None) -> bool:
        if self._token_limit is None:
            return super().has_perm(perm, obj)
        if not self.is_active or perm not in self._token_limit.permissions:
            return False
        return self._token_owner_is_superuser or super().has_perm(perm, obj)

    async def ahas_perm(self, perm: str, obj: Any = None) -> bool:
        if self._token_limit is None:
            return await super().ahas_perm(perm, obj)
        if not self.is_active or perm not in self._token_limit.permissions:
            return False
        return self._token_owner_is_superuser or await super().ahas_perm(perm, obj)

    def get_all_permissions(self, obj: Any = None) -> set[str]:
        if self._token_limit is None:
            return super().get_all_permissions(obj)
        if not self.is_active:
            return set()
        if self._token_owner_is_superuser:
            return set(self._token_limit.permissions)
        return super().get_all_permissions(obj) & self._token_limit.permissions

    async def aget_all_permissions(self, obj: Any = None) -> set[str]:
        if self._token_limit is None:
            return await super().aget_all_permissions(obj)
        if not self.is_active:
            return set()
        if self._token_owner_is_superuser:
            return set(self._token_limit.permissions)
        return await super().aget_all_permissions(obj) & self._token_limit.permissions

    def get_group_permissions(self, obj: Any = None) -> set[str]:
        if self._token_limit is None:
            return super().get_group_permissions(obj)
        return self.get_all_permissions(obj)

    async def aget_group_permissions(self, obj: Any = None) -> set[str]:
        if self._token_limit is None:
            return await super().aget_group_permissions(obj)
        return await self.aget_all_permissions(obj)

    def get_user_permissions(self, obj: Any = None) -> set[str]:
        if self._token_limit is None:
            return super().get_user_permissions(obj)
        return super().get_user_permissions(obj) & self._token_limit.permissions

    async def aget_user_permissions(self, obj: Any = None) -> set[str]:
        if self._token_limit is None:
            return await super().aget_user_permissions(obj)
        return await super().aget_user_permissions(obj) & self._token_limit.permissions

    def has_module_perms(self, app_label: str) -> bool:
        if self._token_limit is None:
            return super().has_module_perms(app_label)
        return any(p.partition(".")[0] == app_label for p in self.get_all_permissions())

    async def ahas_module_perms(self, app_label: str) -> bool:
        if self._token_limit is None:
            return await super().ahas_module_perms(app_label)
        return any(p.partition(".")[0] == app_label for p in await self.aget_all_permissions())

    # --- the row keeps its real superuser flag ----------------------------------

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self._token_limit is None:
            super().save(*args, **kwargs)
            return
        self.is_superuser = self._token_owner_is_superuser
        try:
            super().save(*args, **kwargs)
        finally:
            self.is_superuser = False

    def refresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        if self._token_limit is None:
            super().refresh_from_db(*args, **kwargs)
            return
        self.is_superuser = self._token_owner_is_superuser
        try:
            super().refresh_from_db(*args, **kwargs)
            self._token_owner_is_superuser = self.is_superuser
        finally:
            self.is_superuser = False


def limit_of(user: Any) -> TokenLimit | None:
    """The limit ``user`` carries: ``None`` for a session, an ordinary token, ``None``."""
    return getattr(user, "_token_limit", None)


def is_limited(user: Any) -> bool:
    """Whether ``user`` is acting through a group-limited token."""
    return limit_of(user) is not None


def build_limit(owner: Any, groups: Iterable[Group]) -> TokenLimit:
    """What a token for ``owner`` carrying ``groups`` holds. A group the owner
    isn't in counts for nothing, unless the owner is a superuser."""
    from django.contrib.auth.models import Permission

    chosen = {g.pk: g.name for g in groups}
    member = set(owner.groups.filter(pk__in=chosen).values_list("pk", flat=True)) if chosen else set()
    usable = set(chosen) if owner.is_superuser or getattr(owner, "_token_owner_is_superuser", False) else member
    every: set[str] = set()
    from_member: set[str] = set()
    if usable:
        rows = Permission.objects.filter(group__in=usable).values_list(
            "content_type__app_label", "codename", "group__pk"
        )
        for app_label, codename, group_pk in rows:
            every.add(f"{app_label}.{codename}")
            if group_pk in member:
                from_member.add(f"{app_label}.{codename}")
    return TokenLimit(
        permissions=frozenset(every),
        member_permissions=frozenset(from_member),
        member_groups=frozenset(chosen[pk] for pk in member),
    )


def apply(token: APIToken) -> bool:
    """Hold ``token.user`` to the token's groups. False when the User model
    can't be (a project's own model without :class:`TokenLimitedUserMixin`):
    the token must then be refused. Safe to call twice; reads the groups and
    memberships as they are now."""
    if not token.group_limited:
        return True
    user = token.user
    if not isinstance(user, TokenLimitedUserMixin):
        return False
    if not is_limited(user):
        user.limit_to_token(build_limit(user, token.groups.all()))
    return True


def model_refusal(user: Any, model: type[Model], action: str) -> str | None:
    """Why a limited ``user`` may not ``action`` ("view", "add", "change",
    "delete") ``model``, or ``None`` (always, for anyone not limited)."""
    from .model_permissions import has_model_permission

    if not is_limited(user) or has_model_permission(user, model, action):
        return None
    codename = get_permission_codename(action, model._meta)
    return f"This token's groups don't grant {model._meta.app_label}.{codename}"


# ---------------------------------------------------------------------------
# Declaring what a limited token needs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class needs:  # noqa: N801 — read as a function: limited_gate=needs("blog.add_post")
    """A gate asking for every permission named (``app_label.codename``).

    ``change`` on a model grants ``view`` of it, as on the CRUDView routes. For
    ``limited_gate=``: what the token's groups must grant, leaving ordinary
    tokens and sessions to the checks the code already makes."""

    permissions: tuple[str, ...]

    def __init__(self, *permissions: str) -> None:
        if not permissions or not all("." in p for p in permissions):
            raise ValueError("needs() takes one or more 'app_label.codename' permissions")
        object.__setattr__(self, "permissions", permissions)

    def missing(self, user: Any) -> list[str]:
        return [p for p in self.permissions if not _holds(user, p)]

    def __call__(self, user: Any) -> bool:
        return not self.missing(user)


def _holds(user: Any, perm: str) -> bool:
    if user.has_perm(perm):
        return True
    app_label, _, codename = perm.partition(".")
    return codename.startswith("view_") and bool(user.has_perm(f"{app_label}.change_{codename[5:]}"))


def holds_anything(user: Any) -> bool:
    """A gate for what any signed-in person may read (the bundled help): the
    token's groups must still grant something."""
    return bool(user.get_all_permissions())


def gate_for(gate: LimitedGate | None, method: str | None) -> UserGate | None:
    """The gate a REST view declares for ``method``. HEAD is asked as GET."""
    if gate is None or not isinstance(gate, Mapping):
        return gate
    name = (method or "GET").upper()
    return gate.get("GET" if name == "HEAD" else name)


def gate_refusal(gate: UserGate, user: Any) -> str | None:
    """Why a limited ``user`` doesn't pass ``gate``, or ``None``. One that
    raises refuses."""
    try:
        if gate(user):
            return None
    except Exception:  # noqa: BLE001 — a broken gate opens nothing
        logger.exception("limited_gate %r raised; refusing", gate)
    if isinstance(gate, needs):
        return f"This token's groups don't grant {', '.join(gate.missing(user))}"
    return "This token's groups don't grant what this needs"


# ---------------------------------------------------------------------------
# Choosing groups, and saying what a choice allows
# ---------------------------------------------------------------------------


def groups_refusal(owner: Any, groups: Collection[Group], access_level: str) -> str | None:
    """Why a token for ``owner`` may not carry ``groups``, or ``None``.

    An owner's token carries groups the owner is in; a superuser's may carry
    any. ``auth`` tokens manage accounts through endpoints of their own and
    can't be limited. Nothing can be limited when the User model lacks
    :class:`TokenLimitedUserMixin`: such a token would be refused everywhere."""
    if not isinstance(owner, TokenLimitedUserMixin):
        return NO_MIXIN
    if access_level == "auth":
        return "An auth-level token can't be limited to groups."
    if not groups:
        return "Choose at least one group; a token limited to none can't do anything."
    if owner.is_superuser:
        return None
    held = set(owner.groups.values_list("pk", flat=True))
    outside = sorted(g.name for g in groups if g.pk not in held)
    if outside:
        return f"{owner} isn't in {', '.join(outside)}; a token can carry only its owner's groups."
    return None


@dataclass(frozen=True)
class AllowedModel:
    """One line of "this token can": a model and what may be done to it."""

    app: str
    label: str
    actions: tuple[str, ...]


_WRITES = ("add", "change", "delete")


def describe(owner: Any, groups: Iterable[Group], access_level: str) -> list[AllowedModel]:
    """What a token for ``owner`` carrying ``groups`` can do, a line per model,
    computed the way the limit itself is. A read-only token keeps ``view``
    (``change`` grants it) and loses add, change and delete."""
    from django.contrib.auth.models import Permission

    held = build_limit(owner, groups).permissions
    if not held:
        return []
    by_model: dict[tuple[str, str], list[str]] = {}
    codenames = {p.partition(".")[2] for p in held}
    perms: Iterable[Permission] = (
        Permission.objects.filter(codename__in=codenames).select_related("content_type").order_by("pk")
    )
    for perm in perms:
        kind = perm.content_type
        if f"{kind.app_label}.{perm.codename}" not in held:
            continue
        action = perm.codename.removesuffix(f"_{kind.model}")
        if action in _WRITES and access_level == "readonly":
            if action != "change":
                continue
            action = "view"
        elif action not in (*_WRITES, "view"):
            # A custom permission, in the same short form: ``sign_accessreview``
            # reads "sign", ``publish_post`` on another model "publish post".
            action = action.replace("_", " ")
        actions = by_model.setdefault((kind.app_label, kind.name), [])
        if action not in actions:
            actions.append(action)
    order = {"view": 0, "add": 1, "change": 2, "delete": 3}
    return [
        AllowedModel(app, label, tuple(sorted(actions, key=lambda a: order.get(a, 9))))
        for (app, label), actions in sorted(by_model.items())
    ]
