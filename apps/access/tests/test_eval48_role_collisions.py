"""Eval 48, coder A (T2-1): one directory role value means one group,
whatever order the declarations are imported in, and whether the other claim
is a declaration, an ``accepts=`` alias, a ``map_directory_role`` overlay or
a role set on the Access pages. A value that means two is refused at sign-in."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.access import directory, registry, services, system_checks
from apps.access.registry import map_directory_role, register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def clean(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})


def test_an_overlay_alias_made_before_its_group_is_declared_still_collides(clean):
    """Repro A: map_directory_role(..., accepts=[X]) before its group exists,
    then another group declares X. It used to pass and route X to the overlay's
    group (the more privileged one)."""
    map_directory_role("e48 admins", "E48.Admin", accepts=["E48.Reader"])
    with pytest.raises(ValueError, match="already accepted"):
        register_group("e48 readers", permissions=[], directory_role="E48.Reader")


def test_the_system_check_reports_a_collision_whatever_the_order(clean, monkeypatch):
    """Even a collision that slipped in (a registry patched directly, a
    re-declaration) is reported once everything is registered."""
    register_group("e48 readers", permissions=[], directory_role="E48.Reader")
    register_group("e48 admins", permissions=[], directory_role="E48.Admin")
    assert system_checks.check_directory_role_collisions() == []
    registry._role_overlays["e48 admins"] = ("E48.Admin", None, ("E48.Reader",))  # bypassing the import-time check
    errors = system_checks.check_directory_role_collisions()
    assert [e.id for e in errors] == ["access.E001"]
    assert "'E48.Reader'" in errors[0].msg and "e48 admins" in errors[0].msg and "e48 readers" in errors[0].msg


def test_a_colliding_value_is_refused_at_sign_in_and_grants_neither(clean):
    register_group("e48 readers", permissions=[], directory_role="E48.Reader")
    register_group("e48 admins", permissions=[], directory_role="E48.Admin", staff=True)
    sync_groups(source="test")
    registry._role_overlays["e48 admins"] = ("E48.Admin", True, ("E48.Reader",))
    assert directory.sign_in_or_refuse("entra", "oid-r", ["E48.Reader"]) is None
    assert not User.objects.filter(groups__name__startswith="e48").exists()
    # sign_in (the non-refusing call) grants neither group either.
    identity, result = directory.sign_in("entra", "oid-r2", ["E48.Reader"])
    assert not identity.user.groups.exists() and not identity.user.is_staff
    assert "E48.Reader" in result.unknown


def test_a_code_alias_added_after_a_page_role_doesnt_steal_it(clean):
    """Repro B: a group marked on the Access page with role P; a later code
    declaration accepts P. Sign-in with P used to land in the code group."""
    root = User.objects.create_superuser("e48_root", password="p")
    page_group = Group.objects.create(name="e48 page group")
    services.set_directory_role(page_group, "E48.Page", actor=root, source="test")
    register_group("e48 code group", permissions=[], directory_role="E48.Code", accepts=["E48.Page"])
    sync_groups(source="test")
    assert directory.sign_in_or_refuse("entra", "oid-p", ["E48.Page"]) is None
    assert not User.objects.filter(groups__name__in=["e48 page group", "e48 code group"]).exists()
    assert directory.ambiguous_roles(["E48.Page"]) == ["E48.Page"]
    # Roles nobody else claims still sign in.
    assert directory.sign_in_or_refuse("entra", "oid-c", ["E48.Code"]) is not None


def test_the_page_refuses_a_role_an_undeclared_overlay_accepts(clean):
    root = User.objects.create_superuser("e48_root2", password="p")
    local = Group.objects.create(name="e48 local")
    map_directory_role("e48 not yet declared", "E48.Later", accepts=["E48.Alias"])
    with pytest.raises(services.GroupRefused, match="accepted \\(accepts=\\) in code by group 'e48 not yet declared'"):
        services.set_directory_role(local, "E48.Alias", actor=root, source="test")
