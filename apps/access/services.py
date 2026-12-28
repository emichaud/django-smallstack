"""What a user can do, and why: the questions the Access pages answer.

Everything here reads Django's own permission data (superuser flag, groups,
direct permissions) and explains it; nothing decides access. ``user.has_perm``
remains the check every view, API and tool makes.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db.models import Count, Prefetch, Q, QuerySet
from django.utils import timezone

from .context import acting_as
from .models import AccessEvent, ManagedGroup

User = get_user_model()

# The permission each write asks for, on every surface: what Django admin asks
# for the same edit. Superusers hold both.
CHANGE_MEMBERSHIP = "accounts.change_user"
REVOKE_TOKENS = "smallstack.change_apitoken"
#: Reading access (who holds what, every change, the review) is reading
#: accounts: the permission Django admin and Explorer ask to list them. The
#: shipped *Access reviewer* and *User manager* groups grant it.
READ_ACCESS = "accounts.view_user"


def can_read_access(user: Any) -> bool:
    """Whether ``user`` may read the Access pages, REST reads and MCP read
    tools: an active superuser, or active staff holding :data:`READ_ACCESS`."""
    if not (user is not None and getattr(user, "is_authenticated", False) and user.is_active):
        return False
    return bool(user.is_superuser or (user.is_staff and user.has_perm(READ_ACCESS)))


READ_ACCESS_REFUSAL = f"Reading access needs a staff account holding {READ_ACCESS} (the Access reviewer group)."


def perm_name(perm: Permission) -> str:
    return f"{perm.content_type.app_label}.{perm.codename}"


@dataclass
class Grant:
    """One permission a user holds, and every route by which they hold it."""

    perm: str
    label: str
    app_label: str
    model: str
    sources: list[str] = field(default_factory=list)

    @property
    def via_group_only(self) -> bool:
        return bool(self.sources) and all(s.startswith("group:") for s in self.sources)


def effective_permissions(user: Any) -> list[Grant]:
    """Every permission ``user`` holds, with its sources: ``superuser``,
    ``group:<name>`` or ``direct``. Inactive users hold none (as ``has_perm``
    answers), but the list still shows what the account would hold if
    reactivated, marked by the caller."""
    grants: dict[str, Grant] = {}

    def add(perm: Permission, source: str) -> None:
        key = perm_name(perm)
        grant = grants.get(key)
        if grant is None:
            grant = Grant(
                perm=key,
                label=str(perm.name),
                app_label=perm.content_type.app_label,
                model=perm.content_type.model,
            )
            grants[key] = grant
        if source not in grant.sources:
            grant.sources.append(source)

    perms = Permission.objects.select_related("content_type").order_by(
        "content_type__app_label", "content_type__model", "codename"
    )
    if user.is_superuser:
        for perm in perms:
            add(perm, "superuser")
    for group in user.groups.prefetch_related(Prefetch("permissions", queryset=perms)).order_by("name"):
        for perm in group.permissions.all():
            add(perm, f"group:{group.name}")
    for perm in perms.filter(user=user):
        add(perm, "direct")
    return sorted(grants.values(), key=lambda g: (g.app_label, g.model, g.perm))


def grants_by_app(grants: Iterable[Grant]) -> list[tuple[str, list[Grant]]]:
    by_app: dict[str, list[Grant]] = {}
    for grant in grants:
        by_app.setdefault(grant.app_label, []).append(grant)
    return sorted(by_app.items())


@dataclass
class Explanation:
    perm: str
    allowed: bool
    reasons: list[str]
    exists: bool = True


def explain(user: Any, perm: str) -> Explanation:
    """Whether ``user.has_perm(perm)`` is true, and why."""
    perm = perm.strip()
    app, _, codename = perm.partition(".")
    exists = (
        bool(app and codename) and Permission.objects.filter(content_type__app_label=app, codename=codename).exists()
    )
    if not user.is_active:
        return Explanation(perm, False, ["The account is deactivated: an inactive user holds no permissions."], exists)
    if user.is_superuser:
        return Explanation(perm, user.has_perm(perm), ["Superuser: holds every permission."], exists)
    reasons = []
    for group in user.groups.filter(
        permissions__content_type__app_label=app, permissions__codename=codename
    ).distinct():
        reasons.append(f"Member of group {group.name!r}, which grants it.")
    if user.user_permissions.filter(content_type__app_label=app, codename=codename).exists():
        reasons.append("Granted directly on the account.")
    allowed = user.has_perm(perm)
    if not reasons:
        reasons.append("No group grants it and it isn't granted directly." if exists else "No such permission exists.")
    return Explanation(perm, allowed, reasons, exists)


def group_source_event(user: Any, group: Group) -> AccessEvent | None:
    """The event that last added ``user`` to ``group``: who did it, when, from where."""
    return (
        AccessEvent.objects.filter(subject=user, group=group, kind=AccessEvent.Kind.GROUP_ADDED).order_by("-at").first()
    )


# --- Tables -------------------------------------------------------------------


def users_with_access(qs: QuerySet[Any] | None = None) -> QuerySet[Any]:
    """Users annotated for the Access user list: group and direct-permission
    counts and active-token counts, prefetching groups."""
    base = User.objects.all() if qs is None else qs
    return (
        base.annotate(
            direct_permission_count=Count("user_permissions", distinct=True),
            active_token_count=Count("api_tokens", filter=Q(api_tokens__is_active=True), distinct=True),
        )
        .prefetch_related("groups")
        .order_by("username")
    )


def groups_with_counts() -> QuerySet[Any]:
    return (
        Group.objects.annotate(
            member_count=Count("user", distinct=True),
            permission_count=Count("permissions", distinct=True),
        )
        .select_related("managed")
        .order_by("name")
    )


def managed_for(group: Group) -> ManagedGroup | None:
    try:
        return group.managed  # type: ignore[attr-defined,no-any-return]  # the OneToOne's reverse accessor
    except ManagedGroup.DoesNotExist:
        return None


# --- Exports ------------------------------------------------------------------

MATRIX_COLUMNS = (
    "username",
    "email",
    "active",
    "staff",
    "superuser",
    "last_login",
    "permission",
    "permission_name",
    "source",
)


def access_matrix_rows() -> Iterator[dict[str, Any]]:
    """One row per (user, permission, source): the evidence an auditor asks
    for. A user with no permissions still appears once, so the file lists
    every account."""
    for user in User.objects.order_by("username").iterator():
        base = {
            "username": user.get_username(),
            "email": user.email or "",
            "active": user.is_active,
            "staff": user.is_staff,
            "superuser": user.is_superuser,
            "last_login": user.last_login.isoformat() if user.last_login else "",
        }
        grants = effective_permissions(user)
        if not grants:
            yield {**base, "permission": "", "permission_name": "", "source": ""}
            continue
        for grant in grants:
            for source in grant.sources:
                yield {**base, "permission": grant.perm, "permission_name": grant.label, "source": source}


def snapshot() -> dict[str, Any]:
    """The whole access picture as JSON: accounts, groups and findings, dated."""
    from .registry import run_checks

    users = []
    for user in users_with_access():
        users.append(
            {
                "username": user.get_username(),
                "email": user.email or "",
                "active": user.is_active,
                "staff": user.is_staff,
                "superuser": user.is_superuser,
                "last_login": user.last_login.isoformat() if user.last_login else None,
                "date_joined": user.date_joined.isoformat(),
                "groups": sorted(g.name for g in user.groups.all()),
                "direct_permissions": sorted(
                    perm_name(p) for p in user.user_permissions.select_related("content_type")
                ),
                "active_tokens": user.active_token_count,
            }
        )
    groups = []
    for group in groups_with_counts():
        managed = managed_for(group)
        groups.append(
            {
                "name": group.name,
                "members": sorted(group.user_set.values_list("username", flat=True)),
                "permissions": sorted(perm_name(p) for p in group.permissions.select_related("content_type")),
                "declared_in_code": managed is not None,
                "drift": managed.drift() if managed else None,
            }
        )
    return {
        "generated_at": timezone.now().isoformat(),
        "users": users,
        "groups": groups,
        "findings": [f.as_dict() for f in run_checks()],
    }


def user_access_summary(user: Any) -> dict[str, Any]:
    """The short version of the user's Access page, for a tab on another page
    (the User Manager): groups with when and by whom, counts, and the last
    few changes. The full page explains every permission."""
    groups = [{"group": g, "since": group_source_event(user, g)} for g in user.groups.order_by("name")]
    return {
        "groups": groups,
        "direct_permissions": [perm_name(p) for p in user.user_permissions.select_related("content_type")],
        "grant_count": len(effective_permissions(user)),
        "active_tokens": user.api_tokens.filter(is_active=True).count(),
        "events": list(
            AccessEvent.objects.filter(Q(subject=user) | Q(actor=user)).select_related("actor", "group")[:8]
        ),
    }


# --- Lookups ------------------------------------------------------------------


def resolve_user(ref: Any, *, by_email: bool = True) -> Any:
    """A user by username, email or pk. Raises ``LookupError`` naming what
    was tried, so every surface reports a miss the same way. ``by_email=False``
    skips the email lookup, for a caller who may not read accounts (an
    email in, a username back would tell them whose address it is)."""
    text = str(ref or "").strip()
    if not text:
        raise LookupError("A username is required.")
    user = User.objects.filter(username=text).first()
    if user is None and by_email and "@" in text:
        user = User.objects.filter(email__iexact=text).first()
    if user is None and text.isascii() and text.isdigit():
        user = User.objects.filter(pk=int(text)).first()
    if user is None:
        raise LookupError(f"No user {text!r}.")
    return user


def resolve_group(ref: Any, *, list_known: bool = True) -> Group:
    """A group by name or pk. A miss lists the groups unless ``list_known``
    is False (a caller who may not read access)."""
    text = str(ref or "").strip()
    if not text:
        raise LookupError("A group name is required.")
    group = Group.objects.filter(name=text).first()
    if group is None and text.isascii() and text.isdigit():
        group = Group.objects.filter(pk=int(text)).first()
    if group is None and not list_known:
        raise LookupError(f"No group {text!r}.")
    if group is None:
        known = ", ".join(Group.objects.order_by("name").values_list("name", flat=True)) or "(none)"
        raise LookupError(f"No group {text!r}. Groups: {known}")
    return group


# --- The one write --------------------------------------------------------------


class MembershipRefused(PermissionError):
    """The actor may not make this membership change (→ 403 on every surface)."""


def permissions_actor_lacks(actor: Any, group: Group) -> list[str]:
    """The permissions ``group`` grants that ``actor`` doesn't hold, sorted.
    Empty for a superuser. Adding a member to a group hands them all of its
    permissions, so this is what an add would give away beyond the actor's own."""
    granted = {perm_name(p) for p in group.permissions.select_related("content_type")}
    return _beyond(actor, granted)


def permissions_actor_lacks_for_user(actor: Any, user: Any) -> list[str]:
    """The permissions ``user`` holds that ``actor`` doesn't, sorted: the same
    subset rule as :func:`permissions_actor_lacks`, for acting *as* an account
    (minting a token for it hands over everything it holds). A superuser
    ``user`` holds everything, so only a superuser ``actor`` passes."""
    if getattr(user, "is_superuser", False) and user.is_active:
        return [] if getattr(actor, "is_superuser", False) and actor.is_active else ["(superuser)"]
    return _beyond(actor, set(user.get_all_permissions()) if user.is_active else set())


def _held_even_if_inactive(user: Any) -> set[str]:
    """What ``user`` holds, or would hold again once reactivated: an inactive
    account has no permissions for ``has_perm``, but taking over its sign-in
    and then reactivating it hands over everything its groups grant."""
    held = {grant.perm for grant in effective_permissions(user)}
    if user.is_active:
        held |= set(user.get_all_permissions())  # custom backends count too
    return held


def sign_in_refusal(actor: Any, target: Any) -> str:
    """Why ``actor`` may not change ``target``'s password, email or username,
    or send it a set-password link, or "" when they may.

    Whoever controls an account's sign-in acts with all of its permissions,
    so this is the subset rule group membership and minting use: the actor
    must hold every permission the target holds (inactive targets included,
    by what their groups would give back). Only a superuser does this to a
    superuser, and your own account is always yours. The caller still asks
    its own bar (``accounts.change_user`` and staff) first."""
    if getattr(actor, "pk", None) is not None and actor.pk == target.pk:
        return ""
    actor_is_superuser = bool(getattr(actor, "is_superuser", False) and actor.is_active)
    name = target.get_username()
    if target.is_superuser:
        if actor_is_superuser:
            return ""
        return (
            f"Only a superuser may change {name}'s password, email or username, "
            f"or send it a password link: {name} is a superuser."
        )
    missing = _beyond(actor, _held_even_if_inactive(target))
    if not missing:
        return ""
    shown = ", ".join(missing[:10]) + (f" and {len(missing) - 10} more" if len(missing) > 10 else "")
    return (
        f"You can't change {name}'s password, email or username, or send it a password link: {name} holds "
        f"{len(missing)} permission{'s' if len(missing) != 1 else ''} you don't ({shown}). Whoever controls an "
        "account's sign-in acts with all of its permissions, so only someone holding every permission it holds "
        "(or a superuser) may do this."
    )


def account_flags_refusal(
    actor: Any,
    target: Any,
    *,
    is_active: bool,
    is_staff: bool,
    is_superuser: bool | None = None,
) -> str:
    """Why ``actor`` may not give ``target`` these flags, or "" when they may.

    The User Manager's rules, for every other surface that edits the flags
    (Django admin, Explorer): only an active superuser changes a superuser's
    account; nobody removes their own staff access or deactivates their own
    account; and nobody deactivates or un-superusers the last active
    superuser. ``is_superuser=None`` means the surface doesn't edit it. The
    caller still asks its own bar (``accounts.change_user``) first. Changing
    the flags of a wider (non-superuser) account is allowed, as on the User
    Manager: the subset rule covers the password, email and username."""
    was_active, was_staff, was_superuser = bool(target.is_active), bool(target.is_staff), bool(target.is_superuser)
    new_superuser = was_superuser if is_superuser is None else bool(is_superuser)
    if (is_active, is_staff, new_superuser) == (was_active, was_staff, was_superuser):
        return ""
    name = target.get_username()
    if was_superuser and not (getattr(actor, "is_superuser", False) and actor.is_active):
        return f"Only a superuser can change a superuser account: {name} is a superuser."
    if getattr(actor, "pk", None) is not None and actor.pk == target.pk:
        if was_staff and not is_staff:
            return "You can't remove your own staff access."
        if was_active and not is_active:
            return "You can't deactivate your own account."
    if was_superuser and was_active and (not is_active or not new_superuser):
        others = User.objects.filter(is_superuser=True, is_active=True).exclude(pk=target.pk)
        if not others.exists():
            return "You can't deactivate or demote the last active superuser."
    return ""


def revoke_all_refusal(actor: Any, target: Any) -> str:
    """Why ``actor`` may not press *Revoke tokens & sign out* on ``target``'s
    Access page, or "" when they may. The page's ``can_revoke`` and the
    ``user_revoke`` POST both ask this, so the button shows only where the
    POST succeeds (E-dec 1).

    Two permissions open it: ``smallstack.change_apitoken`` (the Token
    manager's, which revokes tokens anywhere) or ``accounts.change_user`` (the
    User manager's: they could deactivate the account, which revokes every
    token and ends every session anyway, so the button is the lesser act). The
    second path carries deactivation's rules (:func:`account_flags_refusal`).
    On both, only a superuser acts on a superuser and nobody acts on their own
    account here (your own tokens are revoked on the Token Manager)."""
    if not (actor is not None and actor.is_active and (actor.is_staff or actor.is_superuser)):
        return "Revoking an account's access needs an active staff account."
    can_tokens = actor.has_perm(REVOKE_TOKENS)
    can_accounts = actor.has_perm(CHANGE_MEMBERSHIP)
    if not (can_tokens or can_accounts):
        return f"You need {REVOKE_TOKENS} or {CHANGE_MEMBERSHIP} to revoke an account's access."
    if actor.pk == target.pk:
        return "You can't revoke your own access here; revoke your own tokens on the Token Manager."
    if target.is_superuser and not actor.is_superuser:
        return "Only a superuser may revoke a superuser's tokens."
    if can_tokens:
        return ""
    return account_flags_refusal(actor, target, is_active=False, is_staff=bool(target.is_staff))


#: The account fields that decide who can sign in as it: a new email takes the
#: password-reset link, a new username the login.
SIGN_IN_FIELDS = ("username", "email")


def _beyond(actor: Any, granted: set[str]) -> list[str]:
    if getattr(actor, "is_superuser", False) and actor.is_active:
        return []
    held = actor.get_all_permissions() if actor.is_active else set()
    return sorted(granted - held)


def directory_refusal(group: Group) -> str:
    """Why nobody here may change ``group``'s membership, or "": the group is
    directory-managed (its declaration, or the Access pages, gave it a
    ``directory_role``), so the
    directory sets membership at sign-in and a local change would be undone
    at the next one. ``SMALLSTACK_DIRECTORY_LOCAL_OVERRIDE`` lifts it."""
    from .directory import local_override_allowed, providers_seen

    managed = managed_for(group)
    if managed is None or not managed.directory_role or local_override_allowed():
        return ""
    where = ", ".join(providers_seen()) or "the directory"
    return (
        f"Membership of {group.name!r} comes from {where} (role {managed.directory_role!r}) and is set at "
        "sign-in. Change it there."
    )


def directory_groups_refusal(before: Any, after: Any) -> str:
    """Why a form may not change membership from ``before`` to ``after`` (two
    iterables of groups), or "": a directory-managed group is added or removed.
    For forms that write ``user.groups`` themselves (Django admin's user form)
    rather than through :func:`set_membership`."""
    changed = set(before) ^ set(after)
    for group in sorted(changed, key=lambda g: g.name):
        refusal = directory_refusal(group)
        if refusal:
            return refusal
    return ""


def _token_lacks(actor: Any, perms: Iterable[str]) -> list[str]:
    """Which of ``perms`` ``actor``'s group-limited token doesn't grant, sorted;
    empty when ``actor`` isn't acting through one."""
    from apps.smallstack.token_groups import limit_of

    limit = limit_of(actor)
    return [] if limit is None else sorted(set(perms) - limit.permissions)


def _shown(perms: list[str]) -> str:
    return ", ".join(perms[:10]) + (f" and {len(perms) - 10} more" if len(perms) > 10 else "")


def membership_refusal(actor: Any, group: Group, member: bool) -> str:
    """Why :func:`set_membership` would refuse ``actor`` this change, or "".
    Asked before the write by surfaces that want to refuse early (an
    approval, at decide time).

    Through a group-limited token, a permission the token's groups don't grant
    is named as the token's ("This token's groups don't grant …"), so the
    refusal doesn't blame an account that holds it."""
    refusal = directory_refusal(group)
    if refusal:
        return refusal
    if not (actor.is_active and (actor.is_staff or actor.is_superuser)):
        return f"{actor.get_username()} is not staff; changing membership needs a staff account."
    if not can_read_access(actor):
        # The read bar every access write asks (REST did; the page, the CLI and
        # an approval now ask it here too; G2-1).
        if _token_lacks(actor, [READ_ACCESS]):
            return f"This token's groups don't grant {READ_ACCESS}, which changing membership needs (to read access)."
        return READ_ACCESS_REFUSAL
    if not actor.has_perm(CHANGE_MEMBERSHIP):
        if _token_lacks(actor, [CHANGE_MEMBERSHIP]):
            return f"This token's groups don't grant {CHANGE_MEMBERSHIP}, which changing membership needs."
        return f"{actor.get_username()} lacks {CHANGE_MEMBERSHIP}, which changing membership needs."
    if member:
        missing = permissions_actor_lacks(actor, group)
        token_lacks = _token_lacks(actor, missing)
        if token_lacks:
            n = len(token_lacks)
            return (
                f"This token's groups don't grant {n} permission{'s' if n != 1 else ''} {group.name!r} carries "
                f"({_shown(token_lacks)}), so it can't add members to it. A token adds to a group only when "
                "its groups grant all of that group's permissions."
            )
        if missing:
            return (
                f"{actor.get_username()} can't add members to {group.name!r}: it grants "
                f"{len(missing)} permission{'s' if len(missing) != 1 else ''} they don't hold ({_shown(missing)}). "
                "Only someone holding all of a group's permissions (or a superuser) may add to it."
            )
    return ""


def set_membership(user: Any, group: Group, member: bool, *, actor: Any, source: str) -> bool:
    """Add ``user`` to ``group`` (``member=True``) or remove them. Every
    surface that changes membership calls this: the Access pages, REST, the
    approved MCP request and the CLI. Returns whether anything changed.

    The change is attributed to ``actor`` from ``source`` (``web:/…``,
    ``rest``, ``mcp:approval:<id>``, ``cli``), and the m2m signal records it
    as an :class:`AccessEvent`, a log line and a history entry. ``None`` is a
    local command. Otherwise, on every surface, ``actor`` must

    - be staff, read access (:data:`READ_ACCESS`) and hold
      :data:`CHANGE_MEMBERSHIP`, and
    - to *add* a member, hold every permission the group carries (see
      :func:`permissions_actor_lacks`), so a User manager can't hand out, or
      take, more than they have. Superusers hold everything; removal needs
      only the first rule.

    A directory-managed group (see :func:`directory_refusal`) is refused
    whoever asks, a local command included: the directory sync is the one
    writer, and it doesn't come through here.

    A refusal raises :class:`MembershipRefused` (a ``PermissionError``).
    """
    refusal = membership_refusal(actor, group, member) if actor is not None else directory_refusal(group)
    if refusal:
        raise MembershipRefused(refusal)
    is_member = user.groups.filter(pk=group.pk).exists()
    if is_member == member:
        return False
    with acting_as(actor, source):
        if member:
            user.groups.add(group)
        else:
            user.groups.remove(group)
    return True


# --- Groups themselves, and direct permissions ------------------------------------
# What Django admin's group form did, on the Access pages: create, rename,
# change what a group grants, delete; and take a direct permission off an
# account (the least-privilege finding's fix). Every write goes through here,
# inside ``acting_as``, so the signals record it like any other change.

ADD_GROUP = "auth.add_group"
MANAGE_GROUPS = "auth.change_group"
DELETE_GROUP = "auth.delete_group"


class GroupRefused(PermissionError):
    """The actor may not make this change to the group (→ a message on the
    page, a CommandError on the CLI, ``status`` over REST: 403 for who's
    asking, 400 for what they sent)."""

    def __init__(self, message: str, status: int = 403) -> None:
        super().__init__(message)
        self.status = status


def declared_in_code(group: Group) -> bool:
    from .registry import declared_groups

    return any(g.name == group.name for g in declared_groups())


def group_refusal(actor: Any, group: Group | None = None, *, action: str) -> str:
    """Why ``actor`` may not ``create`` a group, or ``rename`` / change the
    ``permissions`` of / ``delete`` ``group``, or "".

    A staff account holding the matching ``auth`` permission. A
    directory-managed group's name, permissions and members come from its
    declaration and the directory (``SMALLSTACK_DIRECTORY_LOCAL_OVERRIDE``
    lifts it). A group declared in code can't be renamed or deleted here: the
    sync would recreate it on the next migrate; its permissions can (shown as
    drift until ``groups.py`` says the same). ``actor=None`` is a local
    command (the CLI without ``--user``): the group's own rules still hold."""
    if actor is not None:
        if not (actor.is_active and (actor.is_staff or actor.is_superuser)):
            return f"{actor.get_username()} is not staff; changing groups needs a staff account."
        if not can_read_access(actor):
            # The page asks for it (it shows the group's members and grants);
            # REST and the CLI ask the same here.
            return READ_ACCESS_REFUSAL
        needed = {"create": ADD_GROUP, "delete": DELETE_GROUP}.get(action, MANAGE_GROUPS)
        if not actor.has_perm(needed):
            return f"{actor.get_username()} lacks {needed}, which this needs."
    if group is None:
        return ""
    managed = managed_for(group)
    # A page group's name and permissions are the page's to change, managed or
    # not (only its members come from the directory); a declared one's come
    # from groups.py.
    if managed is not None and managed.directory_role and managed.from_code:
        from .directory import local_override_allowed

        if not local_override_allowed():
            return (
                f"{group.name!r} is directory-managed (role {managed.directory_role!r}): its name, permissions "
                "and members come from its declaration and the directory. Change the declaration in groups.py."
            )
    if action in ("rename", "delete") and declared_in_code(group):
        where = f"{managed.app_label}/groups.py" if managed and managed.app_label else "groups.py"
        return (
            f"{group.name!r} is declared in code ({where}); the sync would make it again. "
            "Change or remove the declaration instead."
        )
    return ""


def _permission(name: str) -> Permission:
    app_label, _, codename = name.partition(".")
    try:
        return Permission.objects.select_related("content_type").get(
            content_type__app_label=app_label, codename=codename
        )
    except Permission.DoesNotExist as exc:
        raise GroupRefused(f"No permission {name!r} (app_label.codename).", 404) from exc


GROUP_NAME_MAX = 150  # auth.Group.name


def normalize_group_name(name: str) -> str:
    """A group name as stored: NFC, without invisible format characters
    (zero-width spaces and joiners), trimmed, every run of whitespace (a
    non-breaking space included) one space."""
    import unicodedata

    text = unicodedata.normalize("NFC", name or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return " ".join(text.split())


def _folded_name(name: str) -> str:
    """The stored form, compatibility-folded and casefolded (G9-7, G11-3)."""
    import unicodedata

    return unicodedata.normalize("NFKC", normalize_group_name(name)).casefold()


#: Letters of the alphabets drawn like Latin (the ones mixed_script_word knows)
#: that read as one Latin letter: UTS #39's confusables for them, single letter
#: to single letter, hand-picked so nothing heavier than this table is needed
#: (T3-10/c1077). Capitals and small letters are listed apart, because a pair
#: can differ by case: Cyrillic В is B, but в is no b; Greek ν is v, but Ν is N.
#: Not covered: one letter for two (rn/m), digits (0/O, 1/l, З/3), Latin's own
#: lookalikes (ɑ, ɡ), and other scripts (mathematical and fullwidth letters are
#: folded by NFKC already).
_CONFUSABLE_LATIN = str.maketrans(
    {
        # Cyrillic
        **dict(zip("АВСЕНІЈКМОРЅТХУҮԚԜӀ", "ABCEHIJKMOPSTXYYQWl")),
        **dict(zip("асеһіјорѕхуүԁԛԝӏ", "acehijopsxyydqwl")),
        # Greek: the letters _GREEK_LOOKALIKES names, the lunate sigma and yot
        **dict(zip("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧϹͿ", "ABEZHIKMNOPTYXCJ")),
        **dict(zip("αγικνορυχϲϳ", "ayikvopuxcj")),
        # Armenian
        **dict(zip("ՕՏՍԼ", "OSUL")),
        **dict(zip("օսհոզց", "ouhnqg")),
        # Cherokee
        **dict(zip("ᎠᎡᎢᎥᎩᎪᎫᎬᎳᎷᎻᎽᏀᏂᏃᏏᏒᏔᏕᏙᏚᏞᏟᏢᏦᏴ", "DRTiYAJEWMHYGhZbRWSVSLCPKB")),
        # Coptic
        **dict(zip("ⲀⲂⲈⲌⲎⲒⲔⲘⲚⲞⲢⲤⲦⲨⲬ", "ABEZHIKMNOPCTYX")),
        **dict(zip("ⲟⲣⲥ", "opc")),
    }
)

#: The two letters of the table NFKC changes (it reads the lunate sigmas Ϲ, ϲ
#: as Σ, ς): read as Latin before it.
_BEFORE_NFKC = str.maketrans({"Ϲ": "C", "ϲ": "c"})


def group_name_keys(name: str) -> frozenset[str]:
    """What two group names must not share any of (G1-1): the stored form,
    compatibility-folded (fullwidth letters, decomposed accents) and casefolded
    (G9-7, G11-3); that form with each small letter of another alphabet drawn
    like a Latin one read as it (Cyrillic ``сор`` is ``cop``); and the same
    with each letter written as its capital first (``тор`` is ``ТОР``, so
    ``top``). Every key is a function of the casefolded form, so case variants
    in any alphabet share all three (``ТОР`` / ``тор``, ``ΝΑ`` / ``να``), and a
    look-alike in either case shares one (:data:`_CONFUSABLE_LATIN`)."""
    import unicodedata

    folded = unicodedata.normalize("NFKC", normalize_group_name(name).translate(_BEFORE_NFKC)).casefold()
    as_written = folded.translate(_CONFUSABLE_LATIN).casefold()  # Cherokee casefolds to capitals
    as_capitals = folded.upper().translate(_CONFUSABLE_LATIN).casefold()
    return frozenset((folded, as_written, as_capitals))


def group_name_key(name: str) -> str:
    """One key of :func:`group_name_keys`, the same for every case of a name and
    for its look-alikes written in capitals (``ТОР``, ``тор`` and ``top`` are
    all ``top``). Uniqueness compares every key: use :func:`group_name_match`."""
    import unicodedata

    folded = unicodedata.normalize("NFKC", normalize_group_name(name).translate(_BEFORE_NFKC)).casefold()
    return folded.upper().translate(_CONFUSABLE_LATIN).casefold()


def group_name_match(name: str, other: str) -> str:
    """How ``other`` matches ``name``: ``"exact"``, ``"case"`` (the same once
    case, spacing and compatibility forms are folded), ``"lookalike"`` (the
    same once letters of another alphabet drawn like Latin ones are read as
    those), or "" when the two are different names."""
    if name == other:
        return "exact"
    if _folded_name(name) == _folded_name(other):
        return "case"
    return "lookalike" if group_name_keys(name) & group_name_keys(other) else ""


#: Scripts with letters drawn like Latin ones (UTS #39's confusables are
#: mostly these): a word mixing two of them is a lookalike of another name.
_LOOKALIKE_SCRIPTS = frozenset({"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "COPTIC"})

#: The Greek letters drawn like Latin ones. The others (μ, Ω, Δ, λ, π, Σ, ...)
#: are used as symbols in Latin names (*μService*, *Ωmega*) and can't be read
#: as a Latin letter, so they count as no script (G1-9).
_GREEK_LOOKALIKES = frozenset("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧαγικνορυχ")


def _script_letters(word: str) -> dict[str, list[str]]:
    """The letters of ``word`` by look-alike script (Greek symbols left out)."""
    import unicodedata

    found: dict[str, list[str]] = {}
    for ch in word:
        if not ch.isalpha():
            continue
        script = unicodedata.name(ch, "").split(" ", 1)[0]
        if script == "GREEK" and unicodedata.normalize("NFD", ch)[0] not in _GREEK_LOOKALIKES:
            continue
        if script in _LOOKALIKE_SCRIPTS:
            found.setdefault(script, []).append(ch)
    return found


def mixed_script_word(name: str) -> str:
    """The first word of ``name`` whose letters come from two of the scripts
    that share shapes (Latin, Cyrillic, Greek, ...), or "". ``t3_сyr`` with a
    Cyrillic ``с`` reads as ``t3_cyr`` (T3-10). Read after NFKC, as uniqueness
    is (G1-8): math-bold or fullwidth letters are Latin ones. A name may hold
    words in different scripts (*Ops Москва*); one word may not mix them.
    Greek letters that look like no Latin one are symbols (*μService*)."""
    import re
    import unicodedata

    folded = unicodedata.normalize("NFKC", name)
    return next((w for w in re.split(r"[\W_]+", folded) if len(_script_letters(w)) > 1), "")


def mixed_script_refusal(name: str) -> str:
    """The refusal for a name :func:`mixed_script_word` finds, naming the
    letter that's out of place, or ""."""
    word = mixed_script_word(name)
    if not word:
        return ""
    letters = _script_letters(word)
    odd = min(letters, key=lambda script: (len(letters[script]), script == "LATIN"))
    return (
        f"{word!r} mixes {' and '.join(sorted(letters))} letters ({letters[odd][0]!r} is {odd}), so it can be read "
        "as another name; write each word in one script."
    )


def colliding_group_names() -> list[list[str]]:
    """The existing groups whose names :func:`group_name_match` says are one
    name (case, spacing or look-alike letters), in sets, each sorted: pairs
    made before a rule refused them. UPGRADING's check calls this, so the doc
    and the rule can't drift (C4-8)."""
    names = sorted(Group.objects.values_list("name", flat=True))
    keys = {name: group_name_keys(name) for name in names}
    parent = {name: name for name in names}

    def root(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if keys[a] & keys[b]:
                parent[root(b)] = root(a)
    sets: dict[str, list[str]] = {}
    for name in names:
        sets.setdefault(root(name), []).append(name)
    return [members for members in sets.values() if len(members) > 1]


def group_name_refusal(name: str, *, group: Group | None = None) -> str:
    """Why ``name`` can't name a group (``group`` when renaming it), or "":
    empty, longer than the column (SQLite would store it, Postgres refuses),
    only digits (it would read as an id on REST and the CLI, which accept a
    group by name or pk), or the name of another group, ignoring case (so
    *Blog editors* and *blog editors* can't both exist)."""
    if not name:
        return "A group needs a name."
    if len(name) > GROUP_NAME_MAX:
        return f"A group name is at most {GROUP_NAME_MAX} characters (this one is {len(name)})."
    if name.isdigit():
        return f"{name!r} is only digits, which reads as a group id; add a word."
    mixed = mixed_script_refusal(name)
    if mixed:
        return mixed
    # Compared in Python: SQLite's iexact folds ASCII only, and lookalikes
    # (non-breaking or doubled spaces, Unicode case) must collide too (G9-7).
    # A case match is named before a look-alike one (G1-1).
    others = Group.objects.exclude(pk=group.pk) if group is not None else Group.objects.all()
    order = {"exact": 0, "case": 1, "lookalike": 2}
    matches = [(how, g) for g in others.only("pk", "name") if (how := group_name_match(name, g.name))]
    if not matches:
        return ""
    how, taken = min(matches, key=lambda m: (order[m[0]], m[1].pk))
    if how == "exact":
        return f"A group named {taken.name!r} already exists."
    if how == "lookalike":
        # The same only once look-alike letters are read as Latin (T3-10/c1077).
        return (
            f"{name!r} looks like the existing group {taken.name!r} (letters of another alphabet drawn "
            "like Latin ones), so the two can't be told apart; choose another name."
        )
    return f"A group named {taken.name!r} already exists. Names are matched ignoring case."


def create_group(name: str, *, actor: Any, source: str) -> Group:
    refusal = group_refusal(actor, action="create")
    if refusal:
        raise GroupRefused(refusal)
    name = normalize_group_name(name)
    bad = group_name_refusal(name)
    if bad:
        raise GroupRefused(bad, 400)
    with acting_as(actor, source):
        return Group.objects.create(name=name)


def rename_group(group: Group, name: str, *, actor: Any, source: str) -> bool:
    """Returns whether the name changed."""
    refusal = group_refusal(actor, group, action="rename")
    if refusal:
        raise GroupRefused(refusal)
    name = normalize_group_name(name)
    if name == group.name:
        return False
    bad = group_name_refusal(name, group=group)
    if bad:
        raise GroupRefused(bad, 400)
    with acting_as(actor, source):
        group.name = name
        group.save(update_fields=["name"])
    return True


def set_group_permission(group: Group, perm: str, held: bool, *, actor: Any, source: str) -> bool:
    """Grant ``perm`` (``app_label.codename``) to the group, or take it away.
    Either needs the actor to hold it themselves (a superuser holds all):
    nobody changes what a group grants beyond what they have. Returns whether
    anything changed."""
    refusal = group_refusal(actor, group, action="permissions")
    if refusal:
        raise GroupRefused(refusal)
    permission = _permission(perm)
    if actor is not None and not actor.is_superuser and not actor.has_perm(perm):
        # Both ways: taking a permission off a group (access.sign_accessreview
        # off Access attester) changes what its members may do as much as
        # giving one does.
        verb, where = ("grant", "give it to") if held else ("remove", "take it off")
        raise GroupRefused(
            f"{actor.get_username()} can't {verb} {perm}: they don't hold it. "
            f"Only someone holding a permission (or a superuser) may {where} a group."
        )
    is_held = group.permissions.filter(pk=permission.pk).exists()
    if is_held == held:
        return False
    with acting_as(actor, source):
        if held:
            group.permissions.add(permission)
        else:
            group.permissions.remove(permission)
    return True


def delete_group(group: Group, *, actor: Any, source: str) -> None:
    """Deleting a group takes what it granted from every member; the members
    stay. Recorded as ``group_deleted`` (and the signals record each member's
    removal). A directory-managed group with members is refused: deleting it
    removes members the directory put there, a local membership change; make
    it local first (which needs ``accounts.change_user``), then delete it."""
    refusal = group_refusal(actor, group, action="delete")
    if refusal:
        raise GroupRefused(refusal)
    managed = managed_for(group)
    if managed is not None and managed.directory_role and group.user_set.exists():
        raise GroupRefused(
            f"{group.name!r} is directory-managed and has members, which the directory put there. "
            "Make it local first, then delete it."
        )
    with acting_as(actor, source):
        group.delete()


def suggested_role(name: str) -> str:
    """A directory role key from a group's name: ``Blog editors`` →
    ``Blog.Editors``. Role keys allow no spaces (an Entra app-role value)."""
    import re

    words = [w for w in re.split(r"[^A-Za-z0-9]+", name or "") if w]
    return ".".join(w[:1].upper() + w[1:] for w in words)[:100]


def directory_role_refusal(actor: Any, group: Group, *, linking: bool = True) -> str:
    """Why ``actor`` may not mark ``group`` directory-managed (or unmark it)
    here, or "". The page's equivalent of ``register_group(...,
    directory_role=)``: needs ``auth.change_group``; a group declared in code
    takes its role from the declaration (``directory_role=`` or
    ``map_directory_role``) instead.

    ``linking`` (setting a role, or changing the role or the staff flag) also
    decides who ends up in the group: from the next sign-in the directory adds
    whoever carries the role, makes them staff if asked, and drops local
    members it doesn't send. So it takes the membership bar as well, the one
    :func:`membership_refusal` applies to adding a member: staff holding
    :data:`CHANGE_MEMBERSHIP` (who may also make an account staff) and every
    permission the group grants. Unmarking keeps the members it has, so it
    needs :data:`CHANGE_MEMBERSHIP` (as removing a member does), not the
    subset rule."""
    refusal = group_refusal(actor, None, action="permissions") if actor is not None else ""
    if refusal:
        return refusal
    if declared_in_code(group):
        return (
            f"{group.name!r} is declared in code: set its directory role there "
            "(register_group(..., directory_role=) or map_directory_role)."
        )
    if actor is not None and not linking and not actor.has_perm(CHANGE_MEMBERSHIP):
        # Making it local again stops the directory removing members, which
        # keeps people in it the directory is taking out: a membership call.
        return (
            f"{actor.get_username()} lacks {CHANGE_MEMBERSHIP}: making {group.name!r} local again keeps members "
            "the directory would remove, which needs the same permission as removing members."
        )
    if actor is not None and linking:
        name = actor.get_username()
        if not actor.has_perm(CHANGE_MEMBERSHIP):
            return (
                f"{name} lacks {CHANGE_MEMBERSHIP}: handing the membership of {group.name!r} to the directory "
                "decides who is in it, which needs the same permission as adding members."
            )
        missing = permissions_actor_lacks(actor, group)
        if missing:
            shown = ", ".join(missing[:10]) + (f" and {len(missing) - 10} more" if len(missing) > 10 else "")
            return (
                f"{name} can't hand the membership of {group.name!r} to the directory: it grants "
                f"{len(missing)} permission{'s' if len(missing) != 1 else ''} they don't hold ({shown}). "
                "Only someone holding all of a group's permissions (or a superuser) may decide who is in it."
            )
    return ""


def check_directory_role(group: Group, role: str, *, actor: Any) -> str:
    """The checks :func:`set_directory_role` makes before writing, on their
    own (a REST PATCH asks them before renaming, so a refused role writes
    nothing, not even a log line; G9-1). Returns the role, validated; raises
    :class:`GroupRefused`."""
    from .directory import directory_groups
    from .registry import role_claims, validate_directory_role

    refusal = directory_role_refusal(actor, group, linking=bool(role))
    if refusal:
        raise GroupRefused(refusal)
    try:
        role = validate_directory_role(role)
    except ValueError as exc:
        raise GroupRefused(str(exc), 400) from exc
    if role:
        # Matched ignoring case (T6-6): Blog.Editors on one group and blog.editors
        # on another would let a directory's casing pick the group.
        key = role.casefold()
        taken = next(
            (m for value, m in directory_groups().items() if value.casefold() == key and m.group_id != group.pk), None
        )
        if taken is not None:
            same = taken.directory_role == role
            raise GroupRefused(
                f"Role {role!r} already belongs to group {taken.group.name!r}."
                + ("" if same else " Role keys are matched ignoring case."),
                400,
            )
        for value, owner, how in role_claims():
            if value.casefold() == key and owner != group.name:
                # One value, one group (T2-1): an accepts= alias counts as much as a directory_role.
                raise GroupRefused(
                    f"Role {role!r} is already {how} in code by group {owner!r}; one role value means one group"
                    + ("." if value == role else " (role keys are matched ignoring case)."),
                    400,
                )
    return role


def set_directory_role(group: Group, role: str, *, staff: bool = False, actor: Any, source: str) -> bool:
    """Mark a group made on the Access pages directory-managed with ``role`` (an
    Entra app-role value, an Okta group name), or unmark it with ``role=""``.

    Managed: from each member's next directory sign-in, membership is exactly
    what the directory sends, and local adds and removals are refused, as for a
    group declared with ``directory_role=``. Its name and permissions stay the
    page's. Current members keep the group until their next directory sign-in
    (someone who never signs in through the directory keeps it; the group page
    lists them for the directory administrator). ``staff`` makes the sync set
    ``is_staff`` on the members it adds.

    Unmarked: the group is local again with the members it has. Both are
    recorded as ``directory_role_set``. Returns whether anything changed."""
    from .record import record

    role = check_directory_role(group, role, actor=actor)
    staff = bool(role) and staff
    managed = managed_for(group)
    before = (managed.directory_role or "", managed.grants_staff) if managed else ("", False)
    if before == (role, staff):
        return False
    with acting_as(actor, source):
        if role:
            ManagedGroup.objects.update_or_create(
                group=group,
                defaults={"source": ManagedGroup.Source.PAGE, "directory_role": role, "grants_staff": staff},
            )
        elif managed is not None:
            managed.delete()  # a page row exists only for the role; the group stays, local
        record(
            AccessEvent.Kind.DIRECTORY_ROLE_SET,
            group=group,
            detail={
                "from": before[0],
                "to": role,
                "staff": staff,
                "from_staff": before[1],
                "members": group.user_set.count(),
            },
        )
    group._state.fields_cache.pop("managed", None)  # the reverse accessor's cached row is stale now
    return True


def direct_permission_refusal(actor: Any, user: Any) -> str:
    """Why ``actor`` may not take a direct permission off ``user``, or "":
    the membership-removal rule (staff holding ``accounts.change_user``), and
    only a superuser touches a superuser's. ``actor=None`` is a local command."""
    if actor is None:
        return ""
    if not (actor.is_active and (actor.is_staff or actor.is_superuser)):
        return f"{actor.get_username()} is not staff; changing permissions needs a staff account."
    if not can_read_access(actor):
        return READ_ACCESS_REFUSAL  # the page asks for it too
    if not actor.has_perm(CHANGE_MEMBERSHIP):
        return f"{actor.get_username()} lacks {CHANGE_MEMBERSHIP}, which this needs."
    if user.is_superuser and not actor.is_superuser:
        return "Only a superuser changes a superuser's permissions."
    return ""


def remove_direct_permission(user: Any, perm: str, *, actor: Any, source: str) -> bool:
    """Take a permission granted directly to the account away (put it in a
    group instead). There is no *add*: a direct grant is what the
    least-privilege finding reports. Returns whether anything changed."""
    refusal = direct_permission_refusal(actor, user)
    if refusal:
        raise GroupRefused(refusal)
    permission = _permission(perm)
    if not user.user_permissions.filter(pk=permission.pk).exists():
        return False
    with acting_as(actor, source):
        user.user_permissions.remove(permission)
    return True


# --- Wire payloads ----------------------------------------------------------------
# One shape for REST, MCP and ``manage.py access --json``: what the Access
# pages show, as JSON.
# The MCP tools derive their outputSchema from these TypedDicts.


class EventPayload(TypedDict):
    """One recorded access change."""

    at: str
    kind: str
    grant: Annotated[bool, "True when the change gave access, False when it took it away."]
    actor: str | None
    subject: str | None
    group: str | None
    permission: str | None
    source: str
    request_id: str
    detail: Annotated[Any, "Kind-specific detail of the change."]


class ExplanationPayload(TypedDict):
    """Whether an account holds a permission, and why."""

    username: str
    permission: str
    allowed: bool
    exists: Annotated[bool, "False when no such permission is defined."]
    reasons: list[str]


class GroupMembershipPayload(TypedDict):
    name: str
    since: Annotated[str | None, "When the account was added, when recorded."]
    added_by: str | None
    source: str | None


class DirectoryIdentityPayload(TypedDict):
    provider: str
    subject: str
    email: str
    last_seen: str
    roles: Annotated[list[Any], "The roles the provider sent at the last sign-in."]


class PermissionGrantPayload(TypedDict):
    permission: Annotated[str, "app_label.codename"]
    name: str
    app: str
    sources: Annotated[list[str], "superuser, group:<name> or direct."]


class UserPayload(TypedDict):
    """Everything the account's Access page shows."""

    username: str
    email: str
    active: bool
    staff: bool
    superuser: bool
    last_login: str | None
    date_joined: str
    directory: list[DirectoryIdentityPayload]
    groups: list[GroupMembershipPayload]
    direct_permissions: list[str]
    permissions: list[PermissionGrantPayload]
    permission_count: int
    active_tokens: int
    events: list[EventPayload]


def _event_payload(event: AccessEvent) -> EventPayload:
    return {
        "at": event.at.isoformat(),
        "kind": event.kind,
        "grant": event.is_grant,
        "actor": event.actor_label or None,
        "subject": event.subject_label or None,
        "group": event.group_label or None,
        "permission": event.permission or None,
        "source": event.source,
        "request_id": event.request_id,
        "detail": event.detail,
    }


def event_payloads(events: Iterable[AccessEvent]) -> list[EventPayload]:
    return [_event_payload(e) for e in events]


def explanation_payload(user: Any, perm: str) -> ExplanationPayload:
    answer = explain(user, perm)
    return {
        "username": user.get_username(),
        "permission": answer.perm,
        "allowed": answer.allowed,
        "exists": answer.exists,
        "reasons": answer.reasons,
    }


def user_payload(user: Any, *, events: int = 10) -> UserPayload:
    """Everything the user's Access page shows: flags, groups with when and by
    whom, direct permissions, every effective permission with its sources,
    live tokens and the last few changes."""
    groups: list[GroupMembershipPayload] = []
    for group in user.groups.order_by("name"):
        since = group_source_event(user, group)
        groups.append(
            {
                "name": group.name,
                "since": since.at.isoformat() if since else None,
                "added_by": (since.actor_label or None) if since else None,
                "source": since.source if since else None,
            }
        )
    grants = effective_permissions(user)
    return {
        "username": user.get_username(),
        "email": user.email or "",
        "active": user.is_active,
        "staff": user.is_staff,
        "superuser": user.is_superuser,
        "last_login": user.last_login.isoformat() if user.last_login else None,
        "date_joined": user.date_joined.isoformat(),
        "directory": [
            {
                "provider": i.provider,
                "subject": i.subject,
                "email": i.email,
                "last_seen": i.last_seen_at.isoformat(),
                "roles": list(i.last_roles or []),
            }
            for i in user.directory_identities.all()
        ],
        "groups": groups,
        "direct_permissions": sorted(perm_name(p) for p in user.user_permissions.select_related("content_type")),
        "permissions": [
            {"permission": g.perm, "name": g.label, "app": g.app_label, "sources": list(g.sources)} for g in grants
        ],
        "permission_count": len(grants),
        "active_tokens": user.api_tokens.filter(is_active=True).count(),
        "events": event_payloads(
            AccessEvent.objects.filter(Q(subject=user) | Q(actor=user)).select_related("actor", "group")[:events]
        ),
    }


def group_payload(group: Group, *, members: bool = True) -> dict[str, Any]:
    managed = managed_for(group)
    data: dict[str, Any] = {
        "name": group.name,
        "declared_in_code": managed is not None and managed.from_code,
        "directory_managed": bool(managed and managed.directory_role),
        "description": managed.description if managed else "",
        "app": managed.app_label if managed else "",
        "directory_role": (managed.directory_role or "") if managed else "",
        "grants_staff": bool(managed and managed.grants_staff),
        "drift": managed.drift() if managed else None,
        "permissions": sorted(perm_name(p) for p in group.permissions.select_related("content_type")),
        "member_count": group.user_set.count(),
    }
    if members:
        data["members"] = list(group.user_set.order_by("username").values_list("username", flat=True))
    return data
