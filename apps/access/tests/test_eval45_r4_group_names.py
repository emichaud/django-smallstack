"""Test Lab evaluation 45, rounds 4-6: group names and renames, ported from
fix/access-eval45-r4.

- T6-6 / T6-7 / T6-12 / G9-7 / G11-3: a group name is unique ignoring case,
  spacing, invisible characters and compatibility forms; at most 150
  characters; never only digits. Role keys a page sets are unique ignoring case.
- G9-3: declarations refuse names and role keys differing only by case, and a
  declaration adopts an existing group whose name differs only by case.
- G9-2: Django admin's group form takes the same name rules.
- T6-8 / G9-5 / G11-1: a pending membership request keeps its group by id
  through a rename, and any rename retitles it.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission

from apps.access import approvals as access_approvals
from apps.access import registry, services
from apps.access.registry import register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()


def perm(name: str) -> Permission:
    app, codename = name.split(".")
    return Permission.objects.get(content_type__app_label=app, codename=codename)


def staff_with(username: str, *perms: str):
    user = User.objects.create_user(username, password="p", is_staff=True, email=f"{username}@example.com")
    user.user_permissions.add(*[perm(p) for p in perms])
    return User.objects.get(pk=user.pk)


@pytest.fixture
def root(db):
    return User.objects.create_superuser("root", "root@example.com", "p")


def test_t6_6_names_and_role_keys_are_unique_ignoring_case(root):
    services.create_group("Blog editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="ignoring case"):
        services.create_group("BLOG EDITORS", actor=root, source="web:/x/")
    other = services.create_group("CLI team", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="ignoring case"):
        services.rename_group(other, "blog editors", actor=root, source="web:/x/")
    services.set_directory_role(Group.objects.get(name="Blog editors"), "Blog.Editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="ignoring case"):
        services.set_directory_role(other, "blog.editors", actor=root, source="web:/x/")


def test_t6_7_and_t6_12_name_length_and_digits(root):
    with pytest.raises(services.GroupRefused, match="at most 150") as long:
        services.create_group("x" * 151, actor=root, source="web:/x/")
    assert long.value.status == 400
    assert services.create_group("x" * 150, actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="only digits"):
        services.create_group("20", actor=root, source="web:/x/")
    group = services.create_group("Team 20", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="only digits"):
        services.rename_group(group, "7", actor=root, source="web:/x/")


def test_g9_7_lookalike_names_collide(root):
    services.create_group("Blog editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("Blog editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("Blog  editors ", actor=root, source="web:/x/")
    services.create_group("Équipe", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("équipe", actor=root, source="web:/x/")


def test_g11_3_invisible_and_compatibility_lookalikes_collide(root):
    services.create_group("Équipe", actor=root, source="web:/x/")
    for twin in ("Équipe", "Équ​ipe"):
        with pytest.raises(services.GroupRefused, match="already exists"):
            services.create_group(twin, actor=root, source="web:/x/")
    services.create_group("G11 Support", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("Ｇ１１ Support", actor=root, source="web:/x/")


def test_g9_3_declarations_refuse_case_variant_names_and_roles(monkeypatch):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    register_group("Blog editors", permissions=[], app_label="tests", directory_role="Blog.Editors")
    with pytest.raises(ValueError, match="only by case"):
        register_group("BLOG EDITORS", permissions=[], app_label="tests")
    with pytest.raises(ValueError, match="ignoring case"):
        register_group("Writers", permissions=[], app_label="tests", directory_role="blog.editors")


def test_g9_3_a_declaration_adopts_a_page_group_differing_only_by_case(monkeypatch, root):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    page = services.create_group("Blog editors", actor=root, source="web:/x/")
    register_group("BLOG EDITORS", permissions=[], app_label="tests")
    sync_groups()
    assert list(Group.objects.filter(name__iexact="blog editors").values_list("pk", "name")) == [
        (page.pk, "BLOG EDITORS")
    ]


def test_t6_8_a_pending_membership_request_keeps_its_group_through_a_rename(root):
    support = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    agent = staff_with("agent", "accounts.view_user")
    req = access_approvals.request_membership_change(carol, support, True, actor=agent, reason="helpdesk")
    services.rename_group(support, "Support team", actor=root, source="web:/x/")
    impostor = services.create_group("Support", actor=root, source="web:/x/")
    impostor.permissions.add(perm("accounts.delete_user"))
    req.refresh_from_db()
    plan = access_approvals.proposal(req)
    assert plan["group"].pk == support.pk and plan["group_name"] == "Support team"


def test_g9_5_a_rename_retitles_pending_membership_requests(root):
    support = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    req = access_approvals.request_membership_change(
        carol, support, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    services.rename_group(support, "Support team", actor=root, source="web:/x/")
    req.refresh_from_db()
    assert req.title == "Add carol to Support team" and req.context["group"] == "Support team"


def test_g11_1_and_g9_5_a_rename_on_any_surface_rebuilds_the_title(client, root):
    victim = Group.objects.create(name="victim")
    target = User.objects.create_user("g11_victim", password="p")
    req = access_approvals.request_membership_change(
        target, victim, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    client.force_login(root)
    client.post(f"/admin/auth/group/{victim.pk}/change/", {"name": "Victims team"})  # Django admin, not the service
    req.refresh_from_db()
    assert req.title == "Add g11_victim to Victims team"


def test_g9_2_the_admin_group_form_takes_the_name_rules(client):
    gm = staff_with("g9gm", "auth.add_group", "auth.change_group", "auth.view_group", "accounts.view_user")
    team = Group.objects.create(name="Support team")
    client.force_login(gm)
    client.post(f"/admin/auth/group/{team.pk}/change/", {"name": "20"})
    client.post("/admin/auth/group/add/", {"name": "support TEAM"})
    assert Group.objects.get(pk=team.pk).name == "Support team"
    assert not Group.objects.filter(name="support TEAM").exists()
