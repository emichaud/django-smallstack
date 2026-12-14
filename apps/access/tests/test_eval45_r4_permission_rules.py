"""Test Lab evaluation 45, rounds 4-6: the permission and membership rules on
every road a group is changed by, ported from fix/access-eval45-r4.

- T6-1: the REST group writes work for a Bearer caller (they were refused by
  Django's CSRF check before reaching the API's own).
- T6-2 / G6-2 / G6-3 / G7-7: linking a group to the directory (or changing its
  role or staff flag) decides who is in it, so it takes the membership bar;
  making it local again takes accounts.change_user.
- G6-9: taking a permission off a group needs holding it, as granting does.
- G9-8: Django admin's group form keeps that rule (an editor could give their
  own group a permission they didn't hold).
"""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command
from django.test import Client

from apps.access import directory, services
from apps.access.group_forms import GroupRulesForm
from apps.access.models import ManagedGroup
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
BASE = "/smallstack/api/access/"
GROUP_EDITOR = ("auth.add_group", "auth.change_group", "auth.delete_group", "accounts.view_user")
GROUP_STAFF = (*GROUP_EDITOR, "auth.view_group")


def perm(name: str) -> Permission:
    app, codename = name.split(".")
    return Permission.objects.get(content_type__app_label=app, codename=codename)


def staff_with(username: str, *perms: str):
    user = User.objects.create_user(username, password="p", is_staff=True, email=f"{username}@example.com")
    user.user_permissions.add(*[perm(p) for p in perms])
    return User.objects.get(pk=user.pk)


def bearer(user, level: str = "auth") -> dict[str, str]:
    _token, raw = APIToken.create_token(user=user, name=f"t-{level}", access_level=level)
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


@pytest.fixture
def admins(db):
    """A group that grants more than a group editor holds."""
    group = Group.objects.create(name="Finance admins")
    group.permissions.add(perm("accounts.change_user"), perm("accounts.delete_user"))
    return group


# --- T6-1: the REST group writes work for a Bearer caller with CSRF enforced -----------


def test_t6_1_bearer_group_writes_pass_django_csrf(db):
    gm = staff_with("gm", *GROUP_EDITOR, "accounts.change_user")
    client = Client(enforce_csrf_checks=True)  # the test client skips CSRF otherwise
    h = bearer(gm)
    resp = client.post(BASE + "groups/", json.dumps({"name": "Helpdesk"}), content_type="application/json", **h)
    assert resp.status_code == 201, resp.content[:200]
    assert Group.objects.filter(name="Helpdesk").exists()
    resp = client.patch(
        BASE + "groups/Helpdesk/", json.dumps({"name": "Help desk"}), content_type="application/json", **h
    )
    assert resp.status_code == 200 and Group.objects.filter(name="Help desk").exists()
    resp = client.patch(
        BASE + "groups/Help desk/",
        json.dumps({"directory_role": "Help.Desk"}),
        content_type="application/json",
        **h,
    )
    assert resp.status_code == 200 and ManagedGroup.objects.get(group__name="Help desk").directory_role == "Help.Desk"
    resp = client.delete(BASE + "groups/Help desk/", **h)
    assert resp.status_code == 200 and not Group.objects.filter(name="Help desk").exists()


def test_t6_1_a_session_write_still_needs_the_csrf_token(db):
    gm = staff_with("gm", *GROUP_EDITOR)
    client = Client(enforce_csrf_checks=True)
    client.force_login(gm)
    resp = client.post(BASE + "groups/", json.dumps({"name": "Forged"}), content_type="application/json")
    assert resp.status_code == 403 and not Group.objects.filter(name="Forged").exists()


# --- T6-2 / G6-2 / G6-3 / G7-7: handing membership to the directory is a membership write


def test_t6_2_group_editor_without_change_user_cannot_link_a_group(admins):
    editor = staff_with("ge", *GROUP_EDITOR)  # can edit groups, can't change membership
    with pytest.raises(services.GroupRefused, match="accounts.change_user"):
        services.set_directory_role(admins, "Finance.Admins", actor=editor, source="web:/x/")
    assert not ManagedGroup.objects.filter(group=admins).exists()
    # The escalation it would have opened: a sign-in carrying the role joins nothing.
    identity, _ = directory.sign_in("entra", "oid-ge", ["Finance.Admins"], email="ge@example.com")
    assert not identity.user.groups.filter(pk=admins.pk).exists()


def test_t6_2_the_subset_rule_applies_to_linking_and_to_the_staff_flag(admins):
    manager = staff_with("um", *GROUP_EDITOR, "accounts.change_user")  # lacks accounts.delete_user
    with pytest.raises(services.GroupRefused, match="accounts.delete_user"):
        services.set_directory_role(admins, "Finance.Admins", actor=manager, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="accounts.delete_user"):
        services.set_directory_role(admins, "Finance.Admins", staff=True, actor=manager, source="web:/x/")
    # Someone holding everything the group grants may; then the one lacking it can't change the role or the flag.
    full = staff_with("full", *GROUP_EDITOR, "accounts.change_user", "accounts.delete_user")
    assert services.set_directory_role(admins, "Finance.Admins", actor=full, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="accounts.delete_user"):
        services.set_directory_role(admins, "Finance.Admins", staff=True, actor=manager, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="accounts.delete_user"):
        services.set_directory_role(admins, "Finance.Other", actor=manager, source="web:/x/")
    # Making it local again keeps the members: the removal bar (change_user), not the subset rule (G7-7).
    editor = staff_with("ge", *GROUP_EDITOR)
    with pytest.raises(services.GroupRefused, match="accounts.change_user"):
        services.set_directory_role(admins, "", actor=editor, source="web:/x/")
    assert services.set_directory_role(admins, "", actor=manager, source="web:/x/")


def test_g6_3_a_group_editor_cannot_strip_local_members_through_the_directory(admins):
    root = User.objects.create_superuser("root", "root@example.com", "p")
    root.groups.add(admins)
    editor = staff_with("ge", *GROUP_EDITOR)
    with pytest.raises(services.GroupRefused):
        services.set_directory_role(admins, "Finance.Admins", actor=editor, source="web:/x/")
    directory.sign_in("entra", "oid-root", [], email="root@example.com")
    assert root.groups.filter(pk=admins.pk).exists()


def test_t6_2_every_surface_refuses(client, admins):
    editor = staff_with("ge", *GROUP_EDITOR)
    # REST
    resp = Client(enforce_csrf_checks=True).patch(
        BASE + f"groups/{admins.name}/",
        json.dumps({"directory_role": "Finance.Admins"}),
        content_type="application/json",
        **bearer(editor),
    )
    assert resp.status_code == 403 and "accounts.change_user" in resp.json()["errors"]["__all__"][0]
    # CLI with --user
    with pytest.raises(CommandError, match="accounts.change_user"):
        call_command("access", "group", "role", admins.name, "Finance.Admins", "--user", "ge", stdout=StringIO())
    # The page: no form offered, and a forged post is refused.
    client.force_login(editor)
    page = client.get(f"/smallstack/access/groups/{admins.pk}/").content.decode()
    assert "Make directory-managed" not in page
    client.post(f"/smallstack/access/groups/{admins.pk}/directory/", {"role": "Finance.Admins"})
    assert not ManagedGroup.objects.filter(group=admins).exists()


def test_t6_2_the_page_still_offers_make_local_to_a_user_manager(client, admins):
    full = User.objects.create_superuser("root", "root@example.com", "p")
    services.set_directory_role(admins, "Finance.Admins", actor=full, source="web:/x/")
    manager = staff_with("um", *GROUP_EDITOR, "accounts.change_user")  # lacks accounts.delete_user
    client.force_login(manager)
    page = client.get(f"/smallstack/access/groups/{admins.pk}/").content.decode()
    assert "Make local" in page and 'name="role"' not in page
    client.force_login(staff_with("ge", *GROUP_EDITOR))  # G7-7: no change_user, no Make local
    assert "Make local" not in client.get(f"/smallstack/access/groups/{admins.pk}/").content.decode()


# --- G6-9: removing a permission from a group needs holding it ---------------------------


def test_g6_9_removing_a_permission_from_a_group_needs_holding_it():
    attester = Group.objects.get(name="Access attester")
    editor = staff_with("ge", *GROUP_EDITOR)
    with pytest.raises(services.GroupRefused, match="can't remove access.sign_accessreview"):
        services.set_group_permission(attester, "access.sign_accessreview", False, actor=editor, source="web:/x/")
    assert attester.permissions.filter(codename="sign_accessreview").exists()


# --- G9-8: Django admin's group form keeps the rule ---------------------------------------


def test_g9_8_the_admin_group_form_keeps_the_permission_rule(client):
    gm = staff_with("g9gm", *GROUP_STAFF)
    team = Group.objects.create(name="Support team")
    gm.groups.add(team)
    client.force_login(gm)
    url = f"/admin/auth/group/{team.pk}/change/"
    assert client.get(url).status_code == 200
    # The escalation: an editor giving their own group what they don't hold.
    grab = [perm("accounts.change_user").pk, perm("accounts.delete_user").pk]
    client.post(url, {"name": "Support team", "permissions": grab})
    gm = User.objects.get(pk=gm.pk)
    assert not gm.has_perm("accounts.change_user") and not team.permissions.exists()
    # Removing one the editor doesn't hold is refused too (G6-9 on this road).
    other = Group.objects.create(name="Finance")
    other.permissions.add(perm("accounts.delete_user"))
    client.post(f"/admin/auth/group/{other.pk}/change/", {"name": "Finance"})
    assert other.permissions.filter(codename="delete_user").exists()
    # A declared group keeps its name.
    attester = Group.objects.get(name="Access attester")
    client.post(f"/admin/auth/group/{attester.pk}/change/", {"name": "Access attester renamed"})
    assert Group.objects.filter(name="Access attester").exists()


def test_g9_8_the_form_offers_only_held_permissions_and_fails_closed():
    gm = staff_with("g9gm", *GROUP_STAFF)
    team = Group.objects.create(name="Support team")
    form = GroupRulesForm(
        {"name": "Support team", "permissions": [perm("accounts.delete_user").pk]}, instance=team, user=gm
    )
    assert not form.is_valid()  # not offered, so not a valid choice
    offered = {services.perm_name(p) for p in form.fields["permissions"].queryset}  # type: ignore[attr-defined]
    assert "auth.change_group" in offered and "accounts.delete_user" not in offered
    assert GroupRulesForm({"name": "Team"}, user=None).is_valid() is False  # no user: nothing changes
    root = User.objects.create_superuser("root", "root@example.com", "p")
    ok = GroupRulesForm(
        {"name": "Support team", "permissions": [perm("accounts.delete_user").pk]}, instance=team, user=root
    )
    assert ok.is_valid(), ok.errors  # a superuser holds all
