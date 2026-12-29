"""Membership from a directory: the identity provider says who holds which
roles, this module makes the directory-managed groups match.

Every identity provider, whatever the protocol, hands a sign-in two things:
who this is (a stable subject) and a list of role strings (an Entra ``roles``
claim, an Okta ``groups`` claim, a header a proxy forwards). Everything from
that list down is the same for all of them and lives here. Reading the claim
is the provider's own few lines: behind a trusted proxy, a principal reader
for :class:`apps.access.providers.proxy.TrustedProxyMiddleware` (presets for
Azure Easy Auth and plain headers ship in :mod:`apps.access.providers`); in
an OIDC or SAML library's callback, one call::

    from apps.access.directory import sign_in_or_refuse

    identity = sign_in_or_refuse("okta", claims["sub"], claims.get("groups"),
                                 email=claims.get("email", ""), name=claims.get("name", ""))
    if identity is None:
        raise PermissionDenied  # no recognised role, a deactivated account…

A project that already knows which account a subject is (its own table keyed
on the object id) links it once with :func:`link_identity` instead, and
``resolve_identity`` / :func:`sign_in_or_refuse` find it by subject after that.

Rules:

- A group is directory-managed when its declaration carries a
  ``directory_role`` (``register_group(..., directory_role="Events.Planner")``
  or ``map_directory_role``). The sync sets the user's directory-managed
  groups to exactly the roles sent; it never touches a group without a role.
- ``roles=None`` (the claim is missing) changes nothing: that is a
  misconfiguration, not "this person holds no roles", and stripping everyone
  who signs in that morning is the wrong answer to it. An empty list does
  strip: the directory says they hold nothing.
- The sync may set ``is_staff`` (a group declared ``staff=True``) and never
  unsets it or touches ``is_superuser``; a superuser is a local decision.
- Every change is recorded like any other, with ``directory:<provider>`` as
  the source, through the same signals.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.utils import timezone

from apps.smallstack.logging import clean_display_text

from .context import acting_as
from .models import AccessEvent, DirectoryIdentity, ManagedGroup
from .record import record
from .registry import accepted_roles, declared_groups, role_collisions

logger = logging.getLogger(__name__)

User = get_user_model()

#: Namespace for the app-role ids the manifest emits: ``uuid5(NAMESPACE, role)``,
#: so a rerun produces the same ids and the provider sees an update, not a
#: second role.
MANIFEST_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://django-smallstack/access/directory-role")


def role_map() -> dict[str, str]:
    """``SMALLSTACK_DIRECTORY_ROLE_MAP``: what the provider sends → the declared
    role, for a provider whose values can't be the key (a Google group email,
    an Okta group that can't be renamed)."""
    mapping = getattr(settings, "SMALLSTACK_DIRECTORY_ROLE_MAP", None) or {}
    return {str(k): str(v) for k, v in dict(mapping).items()}


def normalize_roles(roles: Iterable[Any]) -> list[str]:
    """The claim as the sync compares it: strings, stripped, aliased through
    the role map and then each declaration's ``accepts``, de-duplicated in
    order. Empty values are dropped."""
    aliases = role_map()
    accepted = accepted_roles()
    out: list[str] = []
    for raw in roles:
        value = str(raw or "").strip()
        value = aliases.get(value, value)
        value = accepted.get(value, value)
        if value and value not in out:
            out.append(value)
    return out


def recognised_roles(roles: Iterable[Any] | None) -> list[str]:
    """The roles in ``roles`` (as sent, before the role map) that some
    directory-managed group carries. A sign-in middleware that fails closed
    asks this *before* :func:`sign_in`, so a person holding no recognised role
    gets a 403 without an account being created for them (T2-4)::

        if not recognised_roles(roles):
            return HttpResponseForbidden()
        identity, _ = sign_in(provider, subject, roles, email=email, name=name)
    """
    if roles is None:
        return []
    known = set(directory_groups())
    clashes = role_collisions(page_role_claims())
    return [r for r in normalize_roles(roles) if r in known and r not in clashes]


def page_role_claims() -> list[tuple[str, str, str]]:
    """``(role, group name, how)`` for each role set on the Access pages, in
    the shape :func:`~apps.access.registry.role_collisions` takes."""
    return [
        (m.directory_role, m.group.name, "set on the Access pages")
        for m in ManagedGroup.objects.filter(source=ManagedGroup.Source.PAGE, directory_role__isnull=False)
        .select_related("group")
        .order_by("group__name")
        if m.directory_role
    ]


def ambiguous_roles(roles: Iterable[Any] | None) -> list[str]:
    """The values in ``roles`` that mean more than one group: one group's
    ``directory_role`` and another's ``accepts`` alias, or a role set on the
    Access pages that code also claims (T2-1). Checked when a sign-in
    happens, whatever order the declarations were imported in;
    :func:`sign_in_or_refuse` refuses such a sign-in and changes nothing,
    and :func:`sync_roles` grants none of them."""
    if roles is None:
        return []
    clashes = role_collisions(page_role_claims())
    if not clashes:
        return []
    aliases = role_map()
    accepted = accepted_roles()
    out: list[str] = []
    for raw in roles:
        value = str(raw or "").strip()
        value = aliases.get(value, value)
        if (value in clashes or accepted.get(value, value) in clashes) and value not in out:
            out.append(value)
    return out


def local_override_allowed() -> bool:
    """``SMALLSTACK_DIRECTORY_LOCAL_OVERRIDE``: whether a local administrator
    may change a directory-managed group's membership anyway. Off: the
    directory is the one source of truth."""
    return bool(getattr(settings, "SMALLSTACK_DIRECTORY_LOCAL_OVERRIDE", False))


def directory_groups() -> dict[str, ManagedGroup]:
    """Every directory-managed group, by role."""
    return {
        m.directory_role: m
        for m in ManagedGroup.objects.filter(directory_role__isnull=False).select_related("group")
        if m.directory_role
    }


def providers_seen() -> list[str]:
    """Providers that have signed someone in, for the pages ("membership comes
    from entra")."""
    # order_by() first: Meta.ordering would add user__username to the
    # SELECT DISTINCT and return one row per identity (T2-2).
    return sorted(DirectoryIdentity.objects.order_by().values_list("provider", flat=True).distinct())


# --- Identity -------------------------------------------------------------------

_USERNAME_CLEAN = re.compile(r"[^A-Za-z0-9_.@+-]+")


def _free_username(preferred: str, fallback: str) -> str:
    base = _USERNAME_CLEAN.sub("", preferred or "")[:140] or _USERNAME_CLEAN.sub("", fallback)[:140]
    candidate = base
    n = 2
    while User.objects.filter(username__iexact=candidate).exists():
        candidate = f"{base}{n}"
        n += 1
    return candidate


def _split_name(name: str) -> tuple[str, str]:
    first, _, last = (name or "").strip().partition(" ")
    return first[:150], last.strip()[:150]


def _fill_display_name(user: Any, name: str) -> None:
    """Give a first-seen account the provider's name as its profile display
    name, only when it has none: without it the topbar and profile showed the
    email-derived username (evaluation 56, T1-10). A name the person set is
    never overwritten, and later sign-ins don't touch it.

    The profile cached on *user* (the one the sign-in's page renders from) is
    given the name too, so the first page shows it, not only the next (H1-6)."""
    name = (name or "").strip()
    if not name or not django_apps.is_installed("apps.profile"):
        return
    from apps.profile.models import UserProfile

    max_length = UserProfile._meta.get_field("display_name").max_length or 100
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if not profile.display_name:
        filled = UserProfile.objects.filter(pk=profile.pk, display_name="").update(display_name=name[:max_length])
        if filled:
            profile.display_name = name[:max_length]
        else:  # set meanwhile by someone else: theirs stands
            profile.refresh_from_db(fields=["display_name"])
        # Cache this (current) profile on the user: the one the post_save signal
        # cached when the account was created still has the empty name.
        user.profile = profile


def resolve_identity(
    provider: str,
    subject: str,
    *,
    email: str = "",
    name: str = "",
    create: bool = True,
    link_by_email: bool = True,
) -> DirectoryIdentity | None:
    """The account behind ``(provider, subject)``, created or linked on first
    sight. Returns ``None`` only when ``create=False`` and nothing matches.

    Matching is by subject. On a miss a new account is created (unusable
    password, not staff, not superuser), recorded from ``directory:<provider>``.

    Linking by email is **off** by default (``SMALLSTACK_DIRECTORY_LINK_BY_EMAIL``)
    because an account's email is set by the person who holds it (the profile
    page) and nothing verifies it: matching on it hands the next new directory
    subject with that address to whoever typed it (L-1). :func:`link_identity`
    is the deliberate, recommended way to attach an existing account. With the
    setting on, and ``link_by_email`` (the caller's word that ``email`` comes
    from the provider verified; the Easy Auth reader passes ``False``), the
    subject is linked to an existing account only when exactly one account has
    that email (case-insensitively) and it is **pre-provisioned**: active, not
    staff, not superuser, no usable password (an invited account that never
    set one, one an administrator made for SSO) and no directory identity of
    any provider. Anything else gets a new account, and the reason is logged.
    The link is recorded as ``identity_linked`` with ``how=email`` and the
    matched address; the subject is pinned from then on and a later email
    change doesn't move it.

    Email and display name are refreshed on every call; ``last_seen_at`` is
    stamped by :func:`sync_roles`, which should follow.
    """
    provider = (provider or "").strip().lower()
    subject = (subject or "").strip()
    if not provider or not subject:
        raise ValueError("resolve_identity needs a provider and the provider's subject for the user.")
    email = _clean_email(email, provider)
    # A name from a header or a claim is shown on every page: no control or
    # invisible format characters, at most what DirectoryIdentity holds (H3-4).
    name = clean_display_text(name or "", DirectoryIdentity._meta.get_field("display_name").max_length or 150)
    source = f"directory:{provider}"
    linked_by_email = False
    with transaction.atomic():
        identity = DirectoryIdentity.objects.select_related("user").filter(provider=provider, subject=subject).first()
        if identity is None:
            if not create:
                return None
            user = None
            if email and link_by_email and getattr(settings, "SMALLSTACK_DIRECTORY_LINK_BY_EMAIL", False):
                user = _email_link_target(email, source)
                linked_by_email = user is not None
            if user is None:
                first, last = _split_name(name)
                taken = bool(email) and User.objects.filter(email__iexact=email).exists()
                with acting_as(None, source):
                    # password=None → unusable: the directory is the only way in.
                    user = User.objects.create_user(
                        _free_username(email.lower(), f"{provider}-{subject}"),
                        email=None if (taken or not email) else email.lower(),
                        first_name=first,
                        last_name=last,
                    )
                logger.info("access: %s created account %s", source, user.get_username())
            _fill_display_name(user, name)
            identity = DirectoryIdentity(
                user=user, provider=provider, subject=subject, last_seen_at=timezone.now(), last_roles=[]
            )
        changed: list[str] = []
        if email and identity.email != email:
            identity.email = email
            changed.append("email")
        if name and identity.display_name != name[:150]:
            identity.display_name = name[:150]
            changed.append("display_name")
        if identity.pk is None:
            identity.save()
            if linked_by_email:
                with acting_as(None, source):
                    _record_link(identity, "email", matched_email=identity.user.email or "")
        elif changed:
            identity.save(update_fields=changed)
    return identity


def _clean_email(email: str | None, provider: str) -> str:
    """The provider's email, or ``""`` when it isn't one. A header or claim can
    carry anything; an address with a control or invisible character (a
    right-to-left override that makes one address read as another) or that
    isn't an email at all is dropped, not stored on the account and shown on
    its pages (evaluation 56, H4-3). The sign-in goes on without an email."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    from apps.smallstack.logging import has_control_or_format_chars

    value = (email or "").strip()
    if not value:
        return ""
    try:
        if has_control_or_format_chars(value):
            raise ValidationError("control or invisible character")
        validate_email(value)
    except ValidationError:
        logger.warning("access: directory:%s sent an email that isn't one (%r); signed in without it", provider, value)
        return ""
    return value


def _email_link_target(email: str, source: str) -> Any:
    """The one pre-provisioned account ``email`` may be linked to, or ``None``
    (logged with the reason). See :func:`resolve_identity`."""
    matches = list(User.objects.filter(email__iexact=email).order_by("pk")[:2])
    if len(matches) != 1:
        if matches:
            logger.warning("access: %s did not link by email: more than one account has %s", source, email)
        return None
    user = matches[0]
    if user.is_superuser:
        # A shared email isn't enough to hand someone the break-glass account.
        why = "superuser"
    elif user.is_staff:
        why = "staff account"
    elif not user.is_active:
        # Reactivating it later would hand it to whoever holds the subject (T2-4).
        why = "deactivated account"
    elif user.has_usable_password():
        # Its holder signs in with a password and set the email themselves (L-1).
        why = "account with a password"
    elif user.directory_identities.exists():
        why = "account already linked to a directory identity"
    else:
        logger.info("access: %s linked to existing account %s by email", source, user.get_username())
        return user
    logger.warning(
        "access: %s did not link %s %s by email; creating a separate account. "
        "link_identity it explicitly if that is really meant.",
        source,
        why,
        user.get_username(),
    )
    return None


def _record_link(identity: DirectoryIdentity, how: str, *, matched_email: str = "") -> None:
    """An identity attached to an account that already existed: an access
    event (a grant), since whoever holds the subject now signs in as it. An
    account the sign-in creates carries its identity from birth; its
    *Account created* event, from ``directory:<provider>``, says so."""
    record(
        AccessEvent.Kind.IDENTITY_LINKED,
        subject=identity.user,
        detail={
            "provider": identity.provider,
            "subject": identity.subject,
            "how": how,
            **({"email": matched_email} if matched_email else {}),
        },
    )


class IdentityConflict(ValueError):
    """:func:`link_identity` was asked to link a subject that already belongs
    to another account, or an account already linked to another subject."""


def link_identity(
    user: Any,
    provider: str,
    subject: str,
    *,
    email: str = "",
    name: str = "",
) -> DirectoryIdentity:
    """Link ``(provider, subject)`` to an account the project already resolved.

    For a project that matches people to accounts its own way (its own table
    keyed on the Entra object id, say) and so can't let :func:`resolve_identity`
    match by email or create an account. Call it once, before the first
    :func:`sync_roles` or :func:`sign_in_or_refuse` for that subject; from then
    on both find the account by subject.

    Linking the same pair to the same account again only refreshes the email
    and display name. It never moves an identity: a subject already linked to
    another account, or an account already linked to another subject of the
    same provider, raises :class:`IdentityConflict`, since either would sign
    one person in as someone else. Unlink in the admin first if that is
    really what's meant.
    """
    provider = (provider or "").strip().lower()
    subject = (subject or "").strip()
    if not provider or not subject:
        raise ValueError("link_identity needs a provider and the provider's subject for the user.")
    if user is None or getattr(user, "pk", None) is None:
        raise ValueError("link_identity needs a saved account.")
    email = (email or "").strip()
    with transaction.atomic():
        identity = DirectoryIdentity.objects.select_for_update().filter(provider=provider, subject=subject).first()
        if identity is not None and identity.user_id != user.pk:
            raise IdentityConflict(
                f"directory:{provider} subject {subject!r} is already linked to another account; it is not moved."
            )
        if identity is None:
            other = DirectoryIdentity.objects.filter(provider=provider, user=user).first()
            if other is not None:
                raise IdentityConflict(
                    f"{user.get_username()} is already linked to directory:{provider} subject {other.subject!r}."
                )
            identity = DirectoryIdentity.objects.create(
                user=user,
                provider=provider,
                subject=subject,
                email=email,
                display_name=(name or "")[:150],
                last_seen_at=timezone.now(),
                last_roles=[],
            )
            logger.info("access: directory:%s linked to account %s by the project", provider, user.get_username())
            _record_link(identity, "project")
            return identity
        changed: list[str] = []
        if email and identity.email != email:
            identity.email = email
            changed.append("email")
        if name and identity.display_name != name[:150]:
            identity.display_name = name[:150]
            changed.append("display_name")
        if changed:
            identity.save(update_fields=changed)
    return identity


# --- The sync -------------------------------------------------------------------


@dataclass
class SyncResult:
    """What one sync did. ``skipped`` means the claim was missing and nothing
    was touched."""

    provider: str
    roles: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    staff_granted: bool = False
    skipped: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed or self.staff_granted)

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "roles": list(self.roles),
            "added": list(self.added),
            "removed": list(self.removed),
            "unknown": list(self.unknown),
            "staff_granted": self.staff_granted,
            "skipped": self.skipped,
        }


_unknown_logged: set[tuple[str, str]] = set()
#: (provider, user pk) already warned about a missing roles claim. A proxy
#: re-sends the claim on every request, so warning each time buried the log.
_missing_logged: set[tuple[str, Any]] = set()


def sync_roles(identity: DirectoryIdentity | Any, roles: Iterable[Any] | None, provider: str) -> SyncResult:
    """Set the user's directory-managed groups to exactly ``roles``.

    ``identity`` is a :class:`DirectoryIdentity` (preferred: its
    ``last_seen_at`` and ``last_roles`` are updated) or a user. ``roles`` is
    the claim as sent; ``None`` means the claim was absent and nothing is
    changed (see the module docstring) and is logged once per account per
    process, since a proxy sends it on every request. A role no declared group carries is
    returned under ``unknown``, logged once per process, and kept on the
    identity for the review; it is not an error.

    Groups without a ``directory_role`` are never touched, so a locally
    granted group survives the sync. Changes are made inside
    ``acting_as(None, "directory:<provider>")`` and recorded by the signals.
    """
    provider = (provider or "").strip().lower()
    if not provider:
        raise ValueError("sync_roles needs the provider's name (the <provider> in directory:<provider>).")
    is_identity = isinstance(identity, DirectoryIdentity)
    user: Any = identity.user if isinstance(identity, DirectoryIdentity) else identity
    result = SyncResult(provider=provider)
    if roles is None:
        if (provider, user.pk) not in _missing_logged:
            _missing_logged.add((provider, user.pk))
            logger.warning(
                "access: directory:%s sent no roles claim for %s; membership left as it was "
                "(logged once per account until the process restarts)",
                provider,
                user.get_username(),
            )
        result.skipped = True
        if is_identity:
            identity.last_seen_at = timezone.now()
            identity.save(update_fields=["last_seen_at"])
        return result

    roles = list(roles)
    # A value that means more than one group (T2-1) grants neither: the sync
    # can't tell which the directory meant. sign_in_or_refuse refuses outright.
    ambiguous = ambiguous_roles(roles)
    if ambiguous:
        mapped = role_map()
        roles = [r for r in roles if mapped.get(str(r or "").strip(), str(r or "").strip()) not in ambiguous]
        result.unknown.extend(ambiguous)
        logger.warning(
            "access: directory:%s sent %s, which more than one group claims; granting none of them",
            provider,
            ", ".join(repr(r) for r in ambiguous),
        )
    result.roles = normalize_roles(roles)
    by_role = directory_groups()
    wanted: dict[int, Group] = {}
    grants_staff = False
    for role in result.roles:
        managed = by_role.get(role)
        if managed is None:
            result.unknown.append(role)
            if (provider, role) not in _unknown_logged:
                _unknown_logged.add((provider, role))
                logger.warning("access: directory:%s sent role %r, which no declared group carries", provider, role)
            continue
        wanted[managed.group_id] = managed.group
        grants_staff = grants_staff or managed.grants_staff

    current = {g.pk: g for g in user.groups.filter(managed__directory_role__isnull=False)}
    to_add = [g for pk, g in wanted.items() if pk not in current]
    to_remove = [g for pk, g in current.items() if pk not in wanted]
    with transaction.atomic(), acting_as(None, f"directory:{provider}"):
        if to_add:
            user.groups.add(*to_add)
            result.added = sorted(g.name for g in to_add)
        if to_remove:
            user.groups.remove(*to_remove)
            result.removed = sorted(g.name for g in to_remove)
        if grants_staff and not user.is_staff:
            user.is_staff = True
            user.save(update_fields=["is_staff"])
            result.staff_granted = True
        if is_identity:
            identity.last_seen_at = timezone.now()
            identity.last_roles = list(result.roles)
            identity.save(update_fields=["last_seen_at", "last_roles"])
    if result.changed:
        logger.info(
            "access: directory:%s synced %s: +%s -%s%s",
            provider,
            user.get_username(),
            result.added,
            result.removed,
            " staff" if result.staff_granted else "",
        )
    return result


def sign_in(
    provider: str,
    subject: str,
    roles: Iterable[Any] | None,
    *,
    email: str = "",
    name: str = "",
    link_by_email: bool = True,
) -> tuple[DirectoryIdentity, SyncResult]:
    """:func:`resolve_identity` then :func:`sync_roles`, the two calls a
    sign-in backend makes, then the account's ``last_login`` is stamped (at
    most every :data:`LAST_LOGIN_EVERY`, since a proxy may call this on every
    request), so a directory user doesn't read as never signed in and the
    dormancy findings see the sign-in (T2-5)."""
    identity = resolve_identity(provider, subject, email=email, name=name, link_by_email=link_by_email)
    assert identity is not None  # create=True
    result = sync_roles(identity, roles, provider)
    _stamp_last_login(identity.user)
    return identity, result


def sign_in_or_refuse(
    provider: str,
    subject: str,
    roles: Iterable[Any] | None,
    *,
    email: str = "",
    name: str = "",
    link_by_email: bool = True,
) -> DirectoryIdentity | None:
    """The fail-closed sign-in: the identity to sign in, or ``None`` to refuse.

    - A subject seen before is **always synced first** (G4-4), so a person IT
      removed from every role (``[]``) loses their directory groups now, not
      never; then refused if no recognised role remains.
    - A subject never seen is refused **before** anything is created when no
      recognised role was sent (T2-4), and signed in otherwise.
    - A missing claim (``None``) changes nothing and is refused.
    - A deactivated account is refused (after the sync): deactivating it here
      is how a local administrator shuts a directory account out.
    - A role that means more than one group (:func:`ambiguous_roles`) is
      refused before anything changes: a configuration error, logged.

    ``provider`` and ``subject`` are normalised as :func:`resolve_identity`
    does (T2-3), so ``"Entra"`` finds the identity ``"entra"`` made.
    """
    provider = (provider or "").strip().lower()
    subject = (subject or "").strip()
    if not provider or not subject:
        return None
    roles = None if roles is None else list(roles)
    ambiguous = ambiguous_roles(roles)
    if ambiguous:
        logger.warning(
            "access: directory:%s refused %s: role %s means more than one group (see manage.py check)",
            provider,
            subject,
            ", ".join(repr(r) for r in ambiguous),
        )
        return None
    known = DirectoryIdentity.objects.filter(provider=provider, subject=subject).exists()
    recognised = recognised_roles(roles)
    if not known and not recognised:
        return None
    identity, _result = sign_in(provider, subject, roles, email=email, name=name, link_by_email=link_by_email)
    if not recognised or not identity.user.is_active:
        return None
    return identity


#: How stale ``last_login`` may get before :func:`sign_in` writes it again.
LAST_LOGIN_EVERY = timedelta(minutes=15)


def _stamp_last_login(user: Any) -> None:
    now = timezone.now()
    if user.last_login is None or now - user.last_login >= LAST_LOGIN_EVERY:
        # update(): last_login is not an access change, so no signal is wanted.
        type(user).objects.filter(pk=user.pk).update(last_login=now)
        user.last_login = now


# --- The manifest ---------------------------------------------------------------
# What a directory administrator needs to create the roles and groups: one
# formatter per provider, each a few lines. Nothing in it is a secret.


@dataclass(frozen=True)
class ManifestRole:
    role: str
    group: str
    description: str
    staff: bool
    #: The suggested directory group name, from ``SMALLSTACK_DIRECTORY_GROUP_PREFIX``.
    directory_group: str

    @property
    def id(self) -> str:
        return str(uuid.uuid5(MANIFEST_NAMESPACE, self.role))


def group_prefix() -> str:
    prefix = getattr(settings, "SMALLSTACK_DIRECTORY_GROUP_PREFIX", "") or ""
    if not prefix:
        prefix = f"APP - {getattr(settings, 'BRAND_NAME', 'SmallStack')} - "
    return str(prefix)


def manifest_roles() -> list[ManifestRole]:
    """Every directory-managed group, as the manifest lists them: the ones
    declared in code and the ones marked on the Access pages."""
    prefix = group_prefix()
    roles = [
        ManifestRole(
            role=spec.directory_role,
            group=spec.name,
            description=spec.description,
            staff=spec.staff,
            directory_group=f"{prefix}{spec.name}",
        )
        for spec in declared_groups()
        if spec.directory_role
    ]
    for managed in ManagedGroup.objects.filter(
        source=ManagedGroup.Source.PAGE, directory_role__isnull=False
    ).select_related("group"):
        roles.append(
            ManifestRole(
                role=managed.directory_role or "",
                group=managed.group.name,
                description=managed.description or f"Members of {managed.group.name}",
                staff=managed.grants_staff,
                directory_group=f"{prefix}{managed.group.name}",
            )
        )
    return sorted(roles, key=lambda r: r.group.lower())


ManifestFormatter = Callable[[list[ManifestRole]], dict[str, Any]]
_formatters: dict[str, ManifestFormatter] = {}


def register_manifest_formatter(provider: str) -> Callable[[ManifestFormatter], ManifestFormatter]:
    """Add a provider's manifest shape: ``@register_manifest_formatter("okta")``
    on a function taking the :class:`ManifestRole` list and returning the
    JSON the provider's administrator feeds to their tooling."""

    def wrap(fn: ManifestFormatter) -> ManifestFormatter:
        _formatters[provider.lower()] = fn
        return fn

    return wrap


def manifest_providers() -> list[str]:
    return sorted(_formatters)


def manifest(provider: str) -> dict[str, Any]:
    """The manifest for ``provider``; ``LookupError`` names the known ones."""
    fn = _formatters.get((provider or "").lower())
    if fn is None:
        raise LookupError(f"No manifest format {provider!r}. Known: {', '.join(manifest_providers())}.")
    return fn(manifest_roles())


@register_manifest_formatter("generic")
def _generic(roles: list[ManifestRole]) -> dict[str, Any]:
    """The plain list: role key, group, suggested directory group name."""
    return {
        "roles": [
            {
                "role": r.role,
                "group": r.group,
                "description": r.description,
                "staff": r.staff,
                "directory_group": r.directory_group,
            }
            for r in roles
        ]
    }


@register_manifest_formatter("entra")
def _entra(roles: list[ManifestRole]) -> dict[str, Any]:
    """Microsoft Entra: the ``appRoles`` array to PATCH onto the app
    registration (ids stable across reruns), and the security group to create
    and assign to each role. Group-to-role assignment needs Entra ID P1."""
    return {
        "appRoles": [
            {
                "id": r.id,
                "allowedMemberTypes": ["User"],
                "description": r.description or f"Members of the {r.group} group.",
                "displayName": r.group,
                "isEnabled": True,
                "value": r.role,
            }
            for r in roles
        ],
        "groups": [{"displayName": r.directory_group, "role": r.role, "roleId": r.id} for r in roles],
    }
