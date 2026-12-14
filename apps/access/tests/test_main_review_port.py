"""Main review (2026-12-13), loop 6: what finishing the eval-45 rounds 4-6 port
onto main needed beyond the branch's own tests (test_round4_fixes.py,
test_round6_fixes.py): the Explorer group form driven through Explorer's own
view (T3-2), case-variant role clashes (T3-7), cross-script lookalike names
(T3-10) and membership requests filed before requests carried a group id
(T4-1)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission

from apps.access import directory, registry, services, system_checks
from apps.access.registry import register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()
EDITOR = ("auth.view_group", "auth.add_group", "auth.change_group", "auth.delete_group", "accounts.view_user")


def perm(name: str) -> Permission:
    app, codename = name.split(".")
    return Permission.objects.get(content_type__app_label=app, codename=codename)


def staff_with(username: str, *perms: str):
    user = User.objects.create_user(username, password="p", is_staff=True)
    user.user_permissions.add(*[perm(p) for p in perms])
    return User.objects.get(pk=user.pk)


# --- T3-2: Explorer's group form is the admin's -------------------------------------
# Driven through Explorer's own pages, as the tester did (/smallstack/explorer/auth/group/<pk>/edit/).

EXPLORER = "/smallstack/explorer/auth/group/"


@pytest.fixture
def explorer(client, settings):
    settings.ROOT_URLCONF = "apps.access.tests.explorer_group_urls"
    editor = staff_with("ge", *EDITOR)
    client.force_login(editor)
    return client, editor


def test_t3_2_an_explorer_edit_cannot_give_a_group_what_the_editor_lacks(explorer):
    client, editor = explorer
    team = Group.objects.create(name="Editors")
    team.user_set.add(editor)
    assert client.get(f"{EXPLORER}{team.pk}/edit/").status_code == 200
    held = [perm(p).pk for p in EDITOR]
    wanted = [*held, perm("accounts.change_user").pk]
    client.post(f"{EXPLORER}{team.pk}/edit/", {"name": "Editors", "permissions": wanted})
    assert not team.permissions.filter(codename="change_user").exists()
    assert not User.objects.get(pk=editor.pk).has_perm("accounts.change_user")


def test_t3_2_an_explorer_edit_cannot_take_off_what_the_editor_lacks(explorer):
    client, _editor = explorer
    target = Group.objects.create(name="Target")
    target.permissions.add(perm("access.sign_accessreview"))
    client.post(f"{EXPLORER}{target.pk}/edit/", {"name": "Target", "permissions": []})
    assert target.permissions.filter(codename="sign_accessreview").exists()


@pytest.mark.parametrize("name", ["EDITORS", "31338", "Edi\u200btors", "Editor" + "s" * 150])
def test_t3_2_an_explorer_create_keeps_the_name_rules(explorer, name):
    client, _editor = explorer
    Group.objects.create(name="Editors")
    before = Group.objects.count()
    client.post(f"{EXPLORER}new/", {"name": name})
    assert Group.objects.count() == before


def test_t3_2_an_explorer_create_with_a_good_name_still_works(explorer):
    client, _editor = explorer
    client.post(f"{EXPLORER}new/", {"name": "Writers", "permissions": [perm("auth.view_group").pk]})
    assert Group.objects.get(name="Writers").permissions.filter(codename="view_group").exists()


# --- T3-10: cross-script lookalikes --------------------------------------------------


@pytest.fixture
def root():
    return User.objects.create_superuser("root", "root@example.com", "p")


@pytest.mark.parametrize("name", ["t3_сyr", "Pаyroll", "Αdmins"])  # Cyrillic es, Cyrillic a, Greek Alpha
def test_t3_10_a_word_mixing_lookalike_scripts_is_refused(root, name):
    with pytest.raises(services.GroupRefused, match="mixes"):
        services.create_group(name, actor=root, source="web:/x/")
    group = services.create_group("Plain", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="mixes"):
        services.rename_group(group, name, actor=root, source="web:/x/")


@pytest.mark.parametrize("name", ["Ops Москва", "Сервис", "Café staff", "Ops 東京"])
def test_t3_10_one_script_per_word_is_fine(root, name):
    assert services.create_group(name, actor=root, source="web:/x/").name == name


# --- T3-7: a case-variant page/declared role is a clash ------------------------------


@pytest.fixture
def clean(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})


def test_t3_7_e001_sees_a_case_variant_page_role(clean, root):
    page = Group.objects.create(name="Page group")
    services.set_directory_role(page, "T3.Clash", actor=root, source="test")
    register_group("Declared group", permissions=[], directory_role="t3.CLASH")
    errors = system_checks.check_directory_role_collisions()
    assert [e.id for e in errors] == ["access.E001"]
    assert "'T3.Clash'" in errors[0].msg and "'t3.CLASH'" in errors[0].msg and "ignoring case" in errors[0].msg
    # The sign-in refuses either spelling (it can't tell which group is meant).
    assert directory.ambiguous_roles(["T3.Clash"]) == ["T3.Clash"]
    assert directory.recognised_roles(["T3.Clash"]) == []


def test_t3_7_w002_names_the_declared_role_a_page_group_kept(clean, root):
    page = Group.objects.create(name="Page group")
    services.set_directory_role(page, "T3.Clash", actor=root, source="test")
    register_group("Declared group", permissions=[], directory_role="t3.CLASH")
    summary = sync_groups()
    assert summary["role_clashes"] == {"Declared group": "Page group"}
    warnings = system_checks.check_declared_roles_applied()
    assert [w.id for w in warnings] == ["access.W002"] and "access.E001" in warnings[0].hint


# --- T4-1: membership requests filed before they carried a group id -----------------


def legacy_request(user, group):
    """A request as filed before 2bbc9bf: the group by name only."""
    from apps.access import approvals as access_approvals

    req = access_approvals.request_membership_change(
        user, group, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    context = dict(req.context)
    context.pop("group_id")
    req.context = context
    req.save(update_fields=["context"])
    return req


def run_backfill():
    import importlib

    from django.apps import apps as global_apps

    importlib.import_module("apps.access.migrations.0010_membership_requests_group_id").backfill(global_apps, None)


def test_t4_1_the_migration_fills_the_group_id_of_a_pending_legacy_request(root):
    support = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    req = legacy_request(carol, support)
    run_backfill()
    req.refresh_from_db()
    assert req.context["group_id"] == support.pk
    # From now on it follows the group through a rename.
    services.rename_group(support, "Support team", actor=root, source="web:/x/")
    services.create_group("Support", actor=root, source="web:/x/")
    req.refresh_from_db()
    from apps.access import approvals as access_approvals

    assert req.title == "Add carol to Support team" and access_approvals.proposal(req)["group"].pk == support.pk


def test_t4_1_a_legacy_request_whose_group_name_moved_is_refused_not_retargeted(root):
    from apps.approvals import services as approvals

    support = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    req = legacy_request(carol, support)
    services.rename_group(support, "Support team", actor=root, source="web:/x/")
    impostor = services.create_group("Support", actor=root, source="web:/x/")
    run_backfill()  # the name moved since filing: no id is guessed
    req.refresh_from_db()
    assert "group_id" not in req.context
    with pytest.raises(approvals.ApprovalError, match="renamed 'Support team'"):
        approvals.approve(req, actor=root)
    req.refresh_from_db()
    assert req.status == "pending"
    assert not impostor.user_set.exists() and not support.user_set.exists()


def test_t4_1_a_legacy_request_with_its_group_unchanged_still_approves(root):
    from apps.approvals import services as approvals

    support = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    req = legacy_request(carol, support)
    approvals.approve(req, actor=root)
    assert support.user_set.filter(pk=carol.pk).exists()
