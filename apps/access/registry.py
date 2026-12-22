"""Groups and access checks an app declares in code.

``register_group`` in an app's ``groups.py`` (imported for every installed
app at startup) ships a Django Group with its permissions, created after each
``migrate`` and kept in step: a permission the code adds is added, one the
code drops is removed, one an administrator added by hand is kept.

``register_check`` in an app's ``access_checks.py`` adds a least-privilege
finding to the Access overview, the report command and the exports, beside
the built-in ones in :mod:`apps.access.checks`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any, TypedDict

from django.contrib.auth.models import Group, Permission

logger = logging.getLogger(__name__)

#: What a directory role key may look like: the value an identity provider
#: puts in a token claim. Entra app-role values allow no spaces; keeping to
#: this everywhere makes one key work for every provider.
DIRECTORY_ROLE_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}\Z")  # \Z: "$" also matches before a final newline


@dataclass(frozen=True)
class GroupSpec:
    name: str
    permissions: tuple[str, ...]
    description: str = ""
    app_label: str = ""
    #: The stable key the directory sends for this group (``Events.Planner``);
    #: "" for a group whose membership is managed here.
    directory_role: str = ""
    #: Members of this group are staff (the sync sets ``is_staff``).
    staff: bool = False
    #: Other values the directory may send for this group (a role renamed in
    #: the directory, a v1 name), read as ``directory_role``. The manifest
    #: lists only ``directory_role``.
    accepts: tuple[str, ...] = ()

    @property
    def directory_roles(self) -> tuple[str, ...]:
        """``directory_role`` then ``accepts``: every value that means this group."""
        return (self.directory_role, *self.accepts) if self.directory_role else ()


_groups: dict[str, GroupSpec] = {}
#: ``map_directory_role`` overlays, by group name: (role, staff or None to keep, accepts).
_role_overlays: dict[str, tuple[str, bool | None, tuple[str, ...]]] = {}


def validate_directory_role(value: str) -> str:
    """``value`` stripped, or ``ValueError`` when it isn't a usable role key."""
    value = (value or "").strip()
    if value and not DIRECTORY_ROLE_PATTERN.match(value):
        raise ValueError(
            f"directory_role {value!r} must be 1-100 of letters, digits, '.', '_' or '-' (no spaces): "
            "it is the value an identity provider puts in a token claim."
        )
    return value


def _validate_accepts(role: str, accepts: Iterable[str]) -> tuple[str, ...]:
    values = tuple(dict.fromkeys(validate_directory_role(a) for a in accepts if (a or "").strip()))
    if values and not role:
        raise ValueError("accepts= names other values for a directory_role; declare the directory_role too.")
    return tuple(a for a in values if a != role)


def role_claims() -> list[tuple[str, str, str]]:
    """``(value, group name, how)`` for every value the code says means a
    group: each declaration's ``directory_role`` and ``accepts`` (overlays
    applied), and the ``map_directory_role`` overlays whose group isn't
    declared (yet), so the answer doesn't depend on import order."""
    out: list[tuple[str, str, str]] = []

    def add(name: str, role: str, accepts: Iterable[str]) -> None:
        if role:
            out.append((role, name, "declared"))
            out.extend((alias, name, "accepted (accepts=)") for alias in accepts)

    for spec in declared_groups():
        add(spec.name, spec.directory_role, spec.accepts)
    for name, (role, _staff, accepts) in _role_overlays.items():
        if name not in _groups:
            add(name, role, accepts)
    return out


def role_collisions(extra: Iterable[tuple[str, str, str]] = ()) -> dict[str, list[tuple[str, str]]]:
    """Values that mean more than one group: value → ``[(group, how), ...]``.
    ``extra`` adds claims from elsewhere (the roles set on the Access pages,
    :func:`apps.access.directory.page_role_claims`). The sign-in refuses a
    value listed here (it can't tell which group the directory meant), and
    ``manage.py check`` reports the code's own (``access.E001``). Values are
    compared ignoring case; each spelling claimed is a key."""
    owners: dict[str, dict[str, str]] = {}
    spellings: dict[str, list[str]] = {}
    for value, group, how in [*role_claims(), *extra]:
        # Ignoring case, as role writes and the sync compare them (T3-7): a
        # page role ``Blog.Editors`` and a declared ``blog.editors`` clash.
        key = value.casefold()
        owners.setdefault(key, {}).setdefault(group, how)
        if value not in spellings.setdefault(key, []):
            spellings[key].append(value)
    return {
        value: sorted(groups.items())
        for key, groups in owners.items()
        if len(groups) > 1
        for value in spellings[key]
    }


def _check_role_unique(name: str, roles: Iterable[str]) -> None:
    """No value may mean two groups, whether it's one's ``directory_role`` or
    an ``accepts`` alias: the sync couldn't tell which the directory meant.
    Checked against every claim made so far (declarations and overlays,
    declared or not); the system check ``access.E001`` and the sign-in look
    again once everything is registered.

    Compared ignoring case (G9-3): ``Blog.Editors`` and ``blog.editors`` on two
    groups would let a directory's casing pick the group."""
    wanted = {r.casefold() for r in roles}
    for value, group, how in role_claims():
        if group != name and value.casefold() in wanted:
            raise ValueError(
                f"directory_role {value!r} is already {how} by group {group!r} (role keys are matched ignoring case)."
            )


def _check_name_unique(name: str) -> None:
    """Two declarations whose names differ only by case or spacing would be
    two groups to the sync but one to anyone reading them (G9-3)."""
    from .services import group_name_match

    for other in _groups:
        if other != name and group_name_match(name, other):
            raise ValueError(
                f"Group {name!r} differs from the declared group {other!r} only by case, spacing or look-alike "
                "letters of another alphabet."
            )


def register_group(
    name: str,
    *,
    permissions: Iterable[str],
    description: str = "",
    app_label: str = "",
    directory_role: str = "",
    staff: bool = False,
    accepts: Iterable[str] = (),
) -> GroupSpec:
    """Declare a group. ``permissions`` are ``app_label.codename`` strings.
    Re-registering the same name replaces the declaration (the last import wins).

    ``directory_role`` makes the group directory-managed: its membership is
    set at sign-in from the roles the identity provider sends (see
    :mod:`apps.access.directory`) and can't be changed here. ``staff=True``
    says members are staff; the sync sets the flag when it adds one.

    ``accepts`` lists other values the directory may send for the same group
    (the old name of a renamed app role), read as ``directory_role`` by this
    declaration only. The manifest lists just ``directory_role``. Prefer it to
    ``SMALLSTACK_DIRECTORY_ROLE_MAP``, which rewrites a value for everything."""
    role = validate_directory_role(directory_role)
    aliases = _validate_accepts(role, accepts)
    _check_name_unique(name)
    _check_role_unique(name, (role, *aliases) if role else ())
    spec = GroupSpec(
        name=name,
        permissions=tuple(dict.fromkeys(permissions)),
        description=description,
        app_label=app_label,
        directory_role=role,
        staff=staff,
        accepts=aliases,
    )
    _groups[name] = spec
    return spec


def map_directory_role(
    group_name: str, directory_role: str, *, staff: bool | None = None, accepts: Iterable[str] = ()
) -> None:
    """Give a group declared elsewhere (one SmallStack ships, say) a directory
    role without re-declaring its permissions, so the declaration stays
    upstream's and the mapping doesn't depend on import order::

        map_directory_role("Access reviewer", "Access.Reviewer")

    Applied when the groups are read; a name no declaration matches is
    reported by ``sync_groups``. ``accepts`` is as for :func:`register_group`."""
    role = validate_directory_role(directory_role)
    aliases = _validate_accepts(role, accepts)
    _check_role_unique(group_name, (role, *aliases) if role else ())
    _role_overlays[group_name] = (role, staff, aliases)


def declared_groups() -> list[GroupSpec]:
    """Every declaration, with ``map_directory_role`` overlays applied."""
    specs = []
    for spec in _groups.values():
        overlay = _role_overlays.get(spec.name)
        if overlay is not None:
            role, staff, accepts = overlay
            spec = replace(spec, directory_role=role, staff=spec.staff if staff is None else staff, accepts=accepts)
        specs.append(spec)
    return sorted(specs, key=lambda g: g.name.lower())


def accepted_roles() -> dict[str, str]:
    """Every declared ``accepts`` alias → the ``directory_role`` it stands for."""
    return {alias: spec.directory_role for spec in declared_groups() for alias in spec.accepts}


def unmatched_overlays() -> list[str]:
    """Group names ``map_directory_role`` named that no declaration matches."""
    return sorted(name for name in _role_overlays if name not in _groups)


def resolve_permissions(names: Iterable[str]) -> tuple[dict[str, Permission], list[str]]:
    """``app_label.codename`` strings → Permission rows, and the names that
    match nothing (a typo, or an app that isn't installed)."""
    found: dict[str, Permission] = {}
    missing: list[str] = []
    wanted = list(names)
    by_app: dict[str, set[str]] = {}
    for name in wanted:
        app, _, codename = name.partition(".")
        by_app.setdefault(app, set()).add(codename)
    for app, codenames in by_app.items():
        for perm in Permission.objects.filter(content_type__app_label=app, codename__in=codenames).select_related(
            "content_type"
        ):
            found[f"{app}.{perm.codename}"] = perm
    for name in wanted:
        if name not in found:
            missing.append(name)
    return found, missing


def sync_groups(*, source: str = "migrate") -> dict[str, Any]:
    """Create and update every declared group. Returns a summary.

    Removes only a permission the declaration itself dropped (so one an
    administrator added by hand is kept, and shows as drift), and never
    deletes a group: a declaration that disappears leaves its group in place,
    marked as no longer declared on the Access pages. The sync doesn't know
    who added a permission, though: if an administrator added one by hand
    that the code later declares and then drops again, the sync removes it.

    A declared name with no matching permission (a typo, or an app not yet
    migrated) is logged, returned under ``missing_permissions`` and kept in
    the stored declaration, so the group shows it as missing drift.

    A declared ``directory_role`` another group already carries: a group no
    longer declared (a declaration renamed, keeping its role) gives it up,
    listed under ``released_roles``; a role set on the Access pages is a clash
    for a person to settle (``access.E001``, which stops ``migrate`` first), so
    the declared group keeps the role it had and the clash is logged and listed
    under ``role_clashes``. Neither aborts the sync.

    A declared name no group carries exactly is adopted from the one group that
    differs only by case or spacing (renamed to the declared spelling). When
    several match equally well (G1-3), none is adopted: the declaration is
    skipped, logged, listed under ``ambiguous`` and reported by ``access.W003``
    until a person renames all but the one it means. A group that only looks
    like the declared name (other letters drawn alike) is never adopted, and the
    declared group isn't made beside it either (the names would collide; G3-1):
    the declaration is skipped, logged, listed under ``lookalike`` and reported
    by ``access.W004`` until a person renames one.
    """
    from .context import acting_as
    from .models import ManagedGroup

    summary: dict[str, Any] = {
        "created": [],
        "updated": [],
        "missing_permissions": {},
        "unmatched_overlays": unmatched_overlays(),
        "released_roles": {},
        "role_clashes": {},
        "adopted": [],
        "ambiguous": {},
        "lookalike": {},
    }
    for name in summary["unmatched_overlays"]:
        logger.warning("access: map_directory_role(%r, …) names a group no declaration matches", name)
    with acting_as(None, source):
        for spec in declared_groups():
            group, created = _declared_group(spec.name)
            if group is None:
                _report_unadopted(spec.name, summary)
                continue
            managed, new_row = ManagedGroup.objects.get_or_create(group=group)
            adopted_role = None
            if not created and (new_row or managed.source == ManagedGroup.Source.PAGE):
                adopted_role = _adopt(group, managed, summary)
            perms, missing = resolve_permissions(spec.permissions)
            if missing:
                summary["missing_permissions"][spec.name] = missing
                logger.warning(
                    "access: group %r declares permissions that don't exist: %s", spec.name, ", ".join(missing)
                )
            declared_now = set(perms) | set(missing)
            declared_before = set(managed.declared_permissions or [])
            current = {
                f"{p.content_type.app_label}.{p.codename}": p for p in group.permissions.select_related("content_type")
            }
            to_add = [perms[n] for n in declared_now if n in perms and n not in current]
            to_remove = [current[n] for n in declared_before - declared_now if n in current]
            if to_add:
                group.permissions.add(*to_add)
            if to_remove:
                group.permissions.remove(*to_remove)
            managed.source = ManagedGroup.Source.CODE  # a declaration wins over a page mapping
            managed.description = spec.description
            managed.app_label = spec.app_label
            managed.declared_permissions = sorted(declared_now)
            if not spec.directory_role or _take_role(spec.directory_role, group, summary):
                managed.directory_role = spec.directory_role or None
                managed.grants_staff = spec.staff
            managed.save()
            if adopted_role is not None:
                _record_adopted_role(group, adopted_role, managed)
            (summary["created"] if created else summary["updated"]).append(spec.name)
    return summary


#: The order a declaration prefers the groups its name matches (G1-3).
_MATCH_TIERS = ("exact", "case", "lookalike")


def declared_group_candidates(name: str) -> tuple[str, list[Group]]:
    """The existing groups a declaration named ``name`` would take: those of
    the best way any matches (an exact name, else ones differing only by case
    or spacing, else look-alikes; G1-3), and that way. More than one group at
    that tier is ambiguous: :func:`sync_groups` adopts none of them and
    ``access.W003`` reports it. ``("", [])`` when nothing matches."""
    from .services import group_name_match

    exact = Group.objects.filter(name=name).first()
    if exact is not None:
        return "exact", [exact]
    found: dict[str, list[Group]] = {}
    for group in Group.objects.only("pk", "name").order_by("pk"):
        how = group_name_match(name, group.name)
        if how:
            found.setdefault(how, []).append(group)
    for how in _MATCH_TIERS:
        if found.get(how):
            return how, found[how]
    return "", []


def _declared_group(name: str) -> tuple[Group | None, bool]:
    """The group a declaration names: by exact name, else the one whose name
    differs only by case or spacing (renamed to the declared spelling, so two
    groups never differ only by those; G9-3), else a new one. ``(None, False)``
    when several groups match equally well (G1-3), or when the only matches
    look like the name in other letters (G3-1): adopting one would rename a
    group someone else named and give its members the declared permissions,
    and making the declared group beside it would break the name rule, so
    which it should be is a person's call."""
    how, candidates = declared_group_candidates(name)
    if len(candidates) > 1 or how == "lookalike":
        return None, False
    if not candidates:
        return Group.objects.create(name=name), True
    group = candidates[0]
    if how != "exact":
        logger.warning("access: group %r is renamed %r to match its declaration", group.name, name)
        group.name = name
        group.save(update_fields=["name"])
    return group, False


def _adopt(group: Group, managed: Any, summary: dict[str, Any]) -> tuple[str, bool]:
    """A declaration names a group that already exists and wasn't declared:
    made on the Access pages or by hand. The declaration takes it over (its
    members get the declared permissions; Django admin groups adopted on a
    first deploy are the common case), so say so: logged and listed under
    ``adopted`` (G7-2). Returns the page directory role (and staff flag) it
    had, so :func:`sync_groups` can record it if the declaration replaces it."""
    members = group.user_set.count()
    summary["adopted"].append(group.name)
    logger.warning(
        "access: the declaration of group %r takes over the existing group of that name (%d member%s); "
        "its members now get the declared permissions",
        group.name,
        members,
        "" if members == 1 else "s",
    )
    return managed.directory_role or "", managed.grants_staff


def _report_unadopted(name: str, summary: dict[str, Any]) -> None:
    """A declaration the sync skipped. Existing groups that only look like it
    (G3-1): logged and listed under ``lookalike``; ``access.W004`` says it again
    on ``migrate`` and ``check`` until a person renames one. Several that match
    it equally well (G1-3): logged and listed under ``ambiguous``;
    ``access.W003`` says it again until a person renames all but one."""
    how, candidates = declared_group_candidates(name)
    names = [g.name for g in candidates]
    if how == "lookalike":
        summary["lookalike"][name] = names
        logger.warning(
            "access: group %r is declared, but existing group%s %s only look%s like it (other letters drawn "
            "alike); none was adopted and the declared group was not made. Rename one of them (access.W004)",
            name,
            "s" if len(names) > 1 else "",
            ", ".join(repr(n) for n in names),
            "" if len(names) > 1 else "s",
        )
        return
    summary["ambiguous"][name] = names
    logger.warning(
        "access: group %r is declared, but %d existing groups match it (%s): %s; none was adopted. "
        "Rename all but the one it means (access.W003)",
        name,
        len(names),
        "ignoring case",
        ", ".join(repr(n) for n in names),
    )


def _record_adopted_role(group: Group, before: tuple[str, bool], managed: Any) -> None:
    """The page directory role an adopted group had, replaced (or dropped) by
    its declaration: recorded as ``directory_role_set`` (G7-2), so the review
    shows who decided membership before."""
    from .models import AccessEvent
    from .record import record

    old_role, old_staff = before
    new_role = managed.directory_role or ""
    if not old_role or (old_role, old_staff) == (new_role, managed.grants_staff):
        return
    record(
        AccessEvent.Kind.DIRECTORY_ROLE_SET,
        group=group,
        detail={
            "from": old_role,
            "to": new_role,
            "staff": managed.grants_staff,
            "from_staff": old_staff,
            "members": group.user_set.count(),
            "declared_by": group.name,
        },
    )


def _take_role(role: str, declared: Group, summary: dict[str, Any]) -> bool:
    """Whether ``declared`` may carry ``role`` now that another group might.
    The role key is unique, so saving it while another row holds it would fail
    the whole sync (T6-3, G7-1).

    - Held by a group no longer declared (a declaration renamed, keeping its
      role): that group goes local, keeping its members; recorded as
      ``directory_role_set`` with the role and staff flag it had (G7-3, G11-7),
      logged, listed under ``released_roles``.
    - Held by a group set on the Access pages: a person decided that, so it's
      left alone; ``access.E001`` reports the clash and stops ``migrate``. Run
      anyway (``--skip-checks``, a direct call), the declared group keeps the
      role it had, and the clash is logged and listed under ``role_clashes``.

    Two current declarations can't share a role (``register_group`` refuses it)."""
    from .models import AccessEvent, ManagedGroup
    from .record import record

    taken = (
        ManagedGroup.objects.filter(directory_role__iexact=role).exclude(group=declared).select_related("group").first()
    )
    if taken is None:
        return True
    other = taken.group
    if taken.source == ManagedGroup.Source.PAGE or other.name in _groups:
        summary["role_clashes"][declared.name] = other.name
        logger.warning(
            "access: group %r declares directory role %r, which group %r carries (set on the Access pages); "
            "left as it was: make %r local or declare another role (access.E001)",
            declared.name,
            role,
            other.name,
            other.name,
        )
        return False
    staff, held = taken.grants_staff, taken.directory_role or role
    taken.directory_role = None
    taken.grants_staff = False
    taken.save(update_fields=["directory_role", "grants_staff"])
    record(
        AccessEvent.Kind.DIRECTORY_ROLE_SET,
        group=other,
        detail={
            "from": held,
            "to": "",
            "staff": staff,
            "members": other.user_set.count(),
            "declared_by": declared.name,
        },
    )
    summary["released_roles"][other.name] = held
    logger.warning(
        "access: group %r declares directory role %r, which group %r (no longer declared) had; %r is local again",
        declared.name,
        role,
        other.name,
        other.name,
    )
    return True


# --- Checks -------------------------------------------------------------------

Severity = str  # "ok" | "info" | "warning" | "danger"


class FindingRow(TypedDict):
    label: Any
    meta: Any


class FindingPayload(TypedDict):
    """One least-privilege finding, as REST and MCP return it."""

    key: str
    title: str
    severity: str
    count: int
    summary: str
    advice: str
    rows: list[FindingRow]


@dataclass
class Finding:
    """One least-privilege finding on the Access overview.

    ``rows`` are the items behind the number, each ``{"label", "href", "meta"}``,
    shown in the drill-down and written to the report.
    """

    key: str
    title: str
    severity: Severity
    count: int
    summary: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    advice: str = ""

    def as_dict(self) -> FindingPayload:
        return {
            "key": self.key,
            "title": self.title,
            "severity": self.severity,
            "count": self.count,
            "summary": self.summary,
            "advice": self.advice,
            "rows": [{"label": r.get("label", ""), "meta": r.get("meta", "")} for r in self.rows],
        }


CheckFn = Callable[[], Finding]
_checks: dict[str, CheckFn] = {}


def register_check(fn: CheckFn) -> CheckFn:
    """Register a finding. The function takes nothing and returns a
    :class:`Finding`; its ``key`` must be unique. Usable as a decorator."""
    _checks[fn.__name__] = fn
    return fn


def run_checks() -> list[Finding]:
    """Every finding, worst first. A check that raises becomes a finding of
    its own rather than taking the page down."""
    order = {"danger": 0, "warning": 1, "info": 2, "ok": 3}
    findings: list[Finding] = []
    for name, fn in _checks.items():
        try:
            findings.append(fn())
        except Exception as exc:
            logger.exception("access: check %s failed", name)
            findings.append(
                Finding(key=name, title=name, severity="warning", count=0, summary=f"This check failed: {exc}")
            )
    findings.sort(key=lambda f: (order.get(f.severity, 9), f.title))
    return findings
