"""What Test Lab evaluation 45 round 4 found in the group writes and pages
(T6-1, T6-2 = G6-2, G6-3, T6-3, T7-1, T7-2), one test per road."""

from __future__ import annotations

import html
import json
import re
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command
from django.test import Client

from apps.access import directory, registry, services
from apps.access.models import AccessEvent, ManagedGroup
from apps.access.registry import register_group, sync_groups
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
BASE = "/smallstack/api/access/"
HX = {"HTTP_HX_REQUEST": "true"}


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


GROUP_EDITOR = ("auth.add_group", "auth.change_group", "auth.delete_group", "accounts.view_user")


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


# --- T6-2 / G6-2 / G6-3: handing membership to the directory is a membership write ------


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


# --- T6-3: a declaration taking a page group's role doesn't break the sync ---------------


# T6-3's "a declaration takes over a page role" is superseded by eval 48's
# access.E001 design (a page role a declaration claims is a clash for a person
# to settle): test_eval45_r4_role_sync_and_periods.py covers it.


# --- T7-1 / T7-2: the pages -------------------------------------------------------------


def test_t7_1_the_messages_container_is_on_every_page_for_out_of_band_messages(client, admins):
    root = User.objects.create_superuser("root", "root@example.com", "p")
    client.force_login(root)
    page = client.get(f"/smallstack/access/groups/{admins.pk}/").content.decode()
    assert re.search(r'<div id="messages-container" class="messages-container"></div>', page)
    # A picker refusal carries its message out of band to that container.
    ge = staff_with("ge", *GROUP_EDITOR, "accounts.change_user")
    client.force_login(ge)
    alice = User.objects.create_user("alice", password="p")
    resp = client.post(f"/smallstack/access/groups/{admins.pk}/members/", {"action": "add", "user": [alice.pk]}, **HX)
    body = html.unescape(resp.content.decode())
    # Round 6 (G8-1): the outcome shows inside the card that changed, where the person acted.
    assert 'class="messages-container card-messages"' in body and "don't hold" in body
    assert not alice.groups.filter(pk=admins.pk).exists()


def test_t7_2_access_pages_have_a_plain_title_and_unique_ids(client, admins):
    root = User.objects.create_superuser("root", "root@example.com", "p")
    client.force_login(root)
    for url in (
        "/smallstack/access/",
        "/smallstack/access/groups/",
        f"/smallstack/access/groups/{admins.pk}/",
        "/smallstack/access/users/",
        f"/smallstack/access/users/{root.pk}/",
        "/smallstack/access/events/",
        "/smallstack/access/reviews/",
        "/smallstack/access/evidence/",
    ):
        html = client.get(url).content.decode()
        title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
        assert "<" not in title and len(title) < 120, (url, title[:80])
        ids = re.findall(r'\sid="([^"]+)"', html)
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        assert not dupes, (url, dupes)


# --- Round 5 gate G7 -----------------------------------------------------------------


def test_g7_1_a_declaration_renamed_keeping_its_role_syncs(monkeypatch):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    register_group("Old editors", permissions=["accounts.view_user"], app_label="tests", directory_role="Blog.Editors")
    sync_groups()
    # The next release renames the declaration and keeps the role.
    del registry._groups["Old editors"]
    register_group("New editors", permissions=["accounts.view_user"], app_label="tests", directory_role="Blog.Editors")
    summary = sync_groups()
    assert ManagedGroup.objects.get(group__name="New editors").directory_role == "Blog.Editors"
    old = ManagedGroup.objects.get(group__name="Old editors")  # kept, shown as no longer declared
    assert old.directory_role is None and old.source == "code"
    assert summary["released_roles"] == {"Old editors": "Blog.Editors"}
    from apps.access.system_checks import check_declared_roles_applied

    assert check_declared_roles_applied() == []


def test_g7_1_the_system_check_reports_a_declared_role_the_database_lacks(monkeypatch):
    from apps.access.system_checks import check_declared_roles_applied

    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    register_group("Editors", permissions=["accounts.view_user"], app_label="tests", directory_role="Blog.Editors")
    sync_groups()
    assert check_declared_roles_applied() == []
    ManagedGroup.objects.filter(group__name="Editors").update(directory_role=None)  # a failed sync
    (warning,) = check_declared_roles_applied()
    assert warning.id == "access.W002" and "Blog.Editors" in warning.msg


def test_g7_3_a_released_page_role_records_its_staff_flag(monkeypatch, admins):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    root = User.objects.create_superuser("root", "root@example.com", "p")
    services.set_directory_role(admins, "Blog.Editors", staff=True, actor=root, source="web:/x/")
    register_group("Declared editors", permissions=[], app_label="tests", directory_role="Blog.Editors")
    sync_groups()
    event = AccessEvent.objects.filter(kind="directory_role_set", group=admins).latest("pk")
    assert event.detail["staff"] is True
