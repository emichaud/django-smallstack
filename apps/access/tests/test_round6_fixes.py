"""The smaller findings of Test Lab evaluation 45 rounds 4 and 5, fixed in
round 6: one test per finding, each shown failing before its fix."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client

from apps.access import approvals as access_approvals
from apps.access import registry, services
from apps.access.models import AccessEvent, ManagedGroup
from apps.access.registry import register_group, sync_groups
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
BASE = "/smallstack/api/access/"


def perm(name: str) -> Permission:
    app, codename = name.split(".")
    return Permission.objects.get(content_type__app_label=app, codename=codename)


def staff_with(username: str, *perms: str):
    user = User.objects.create_user(username, password="p", is_staff=True, email=f"{username}@example.com")
    user.user_permissions.add(*[perm(p) for p in perms])
    return User.objects.get(pk=user.pk)


def bearer(user) -> dict[str, str]:
    _token, raw = APIToken.create_token(user=user, name="t", access_level="auth")
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


EDITOR = ("auth.add_group", "auth.change_group", "auth.delete_group", "accounts.view_user")


@pytest.fixture
def root(db):
    return User.objects.create_superuser("root", "root@example.com", "p")


@pytest.fixture
def api():
    return Client(enforce_csrf_checks=True)


# --- Batch A: the group rules -------------------------------------------------------


def test_t6_4_group_writes_need_the_read_bar_on_every_surface(api):
    blind = staff_with("blind", "auth.add_group", "auth.change_group", "auth.delete_group")  # no view_user
    Group.objects.create(name="Secret ops")
    resp = api.post(BASE + "groups/", json.dumps({"name": "X"}), content_type="application/json", **bearer(blind))
    assert resp.status_code == 403 and not Group.objects.filter(name="X").exists()
    miss = api.patch(BASE + "groups/Nope/", json.dumps({"name": "Y"}), content_type="application/json", **bearer(blind))
    # Refused before any lookup (G9-6): a miss and a hit answer alike, and no names are listed.
    assert miss.status_code == 403 and "Secret ops" not in miss.content.decode()
    noop = api.patch(
        BASE + "groups/Secret ops/", json.dumps({"staff": False}), content_type="application/json", **bearer(blind)
    )
    assert noop.status_code == 403 and "permissions" not in noop.json()
    with pytest.raises(services.GroupRefused, match="accounts.view_user"):
        services.create_group("Z", actor=blind, source="cli")


def test_t6_5_a_refused_patch_saves_nothing(api, root):
    Group.objects.create(name="Blog editors")
    resp = api.patch(
        BASE + "groups/Blog editors/",
        json.dumps({"name": "Blog team", "directory_role": "Has space"}),
        content_type="application/json",
        **bearer(root),
    )
    assert resp.status_code == 400
    assert Group.objects.filter(name="Blog editors").exists() and not Group.objects.filter(name="Blog team").exists()
    assert not AccessEvent.objects.filter(kind="group_renamed").exists()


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


def test_t6_11_make_local_records_the_staff_flag_it_had(root):
    group = services.create_group("Ops", actor=root, source="web:/x/")
    services.set_directory_role(group, "Ops.All", staff=True, actor=root, source="web:/x/")
    services.set_directory_role(group, "", actor=root, source="web:/x/")
    event = AccessEvent.objects.filter(kind="directory_role_set", group=group).latest("pk")
    assert event.detail["from_staff"] is True and event.detail["staff"] is False


def test_g6_9_removing_a_permission_from_a_group_needs_holding_it(monkeypatch):
    attester = Group.objects.get(name="Access attester")
    editor = staff_with("ge", *EDITOR)
    with pytest.raises(services.GroupRefused, match="can't remove access.sign_accessreview"):
        services.set_group_permission(attester, "access.sign_accessreview", False, actor=editor, source="web:/x/")
    assert attester.permissions.filter(codename="sign_accessreview").exists()


def test_g7_2_a_declaration_taking_over_a_page_group_is_said_and_recorded(monkeypatch, root):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    early = services.create_group("Billing", actor=root, source="web:/x/")
    User.objects.create_user("eve", password="p").groups.add(early)
    services.set_directory_role(early, "Billing.All", staff=True, actor=root, source="web:/x/")
    register_group("Billing", permissions=["accounts.view_user"], app_label="tests")
    summary = sync_groups()
    assert summary["adopted"] == ["Billing"]
    event = AccessEvent.objects.filter(kind="directory_role_set", group=early).latest("pk")
    assert event.detail["from"] == "Billing.All" and event.detail["to"] == "" and event.detail["from_staff"] is True
    assert ManagedGroup.objects.get(group=early).source == "code"


def test_g7_4_migrate_prints_what_the_sync_changed(monkeypatch, root, capsys):
    """Adapted to eval 48's access.E001 design: a page role a declaration
    claims is left as it was and printed as a clash; an adoption is printed."""
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    page = services.create_group("Writers", actor=root, source="web:/x/")
    services.set_directory_role(page, "Blog.Editors", actor=root, source="web:/x/")
    register_group("Declared editors", permissions=[], app_label="tests", directory_role="Blog.Editors")
    services.create_group("Billing", actor=root, source="web:/x/")
    register_group("Billing", permissions=[], app_label="tests")
    from django.apps import apps as global_apps

    from apps.access.apps import _sync_groups_after_migrate

    _sync_groups_after_migrate(global_apps.get_app_config("access"), verbosity=1)
    out = capsys.readouterr().out
    assert "group 'Declared editors' declares a directory role that group 'Writers' carries" in out
    assert "access.E001" in out
    assert "the declaration of 'Billing' took over the existing group" in out


def test_g7_5_options_lists_every_method(api, root):
    Group.objects.create(name="Ops")
    allow = api.options(BASE + "groups/", **bearer(root))["Allow"]
    assert {"GET", "POST"} <= set(allow.replace(" ", "").split(","))
    allow = api.options(BASE + "groups/Ops/", **bearer(root))["Allow"]
    assert {"GET", "PATCH", "DELETE"} <= set(allow.replace(" ", "").split(","))


def test_g8_2_the_user_page_message_agrees_with_the_count(client, root):
    one = Group.objects.create(name="One")
    alice = User.objects.create_user("alice", password="p")
    client.force_login(root)
    url = f"/smallstack/access/users/{alice.pk}/groups/"
    resp = client.post(url, {"action": "add", "group": [one.pk]}, follow=True)
    texts = [str(m) for m in resp.context["messages"]]
    assert any("One now includes alice" in t for t in texts), texts



# --- Batch B: the evidence pack -------------------------------------------------------


def test_g6_7_the_changes_sheet_says_what_a_row_alone_does_not(root):
    from datetime import date

    from apps.access import evidence

    group = services.create_group("Writers", actor=root, source="web:/x/")
    group.permissions.add(perm("accounts.view_user"))
    services.rename_group(group, "Authors", actor=root, source="web:/x/")
    services.set_directory_role(group, "Blog.Authors", staff=True, actor=root, source="web:/x/")
    linked = AccessEvent.objects.filter(kind="directory_role_set", group=group).latest("pk")
    assert linked.is_grant  # handing a group to the directory widens access
    services.delete_group(group, actor=root, source="web:/x/")
    deleted = AccessEvent.objects.get(kind="group_deleted", group_label="Authors")
    assert deleted.detail["permissions"] == ["accounts.view_user"]
    assert deleted.detail["directory_role"] == "Blog.Authors"
    today = date.today()
    sheet = next(s for s in evidence.build(today, today, scope="all").sheets if s.key == "changes")
    assert "detail" in sheet.columns
    by_kind = {r["kind"]: r for r in sheet.rows}
    assert json.loads(by_kind["group_renamed"]["detail"])["from"] == "Writers"
    role = json.loads(by_kind["directory_role_set"]["detail"])
    assert (role["to"], role["staff"]) == ("Blog.Authors", True) and by_kind["directory_role_set"]["grant"] is True


def test_t7_8_a_period_out_of_range_is_refused_not_a_500(client, root, api):
    from datetime import date

    from django.core.management import CommandError, call_command

    from apps.access import reviews

    client.force_login(root)
    q = "?from=9999-12-30&to=9999-12-31"
    page = client.get("/smallstack/access/evidence/" + q, follow=True)
    assert page.status_code == 200 and any("between" in str(m) for m in page.context["messages"])
    assert client.get("/smallstack/access/evidence/changes.csv" + q).status_code == 400
    assert client.get("/smallstack/access/evidence.zip" + q).status_code == 400
    rest = api.get(BASE + "evidence/" + q, **bearer(root))
    assert rest.status_code == 400 and "between" in rest.json()["errors"]["__all__"][0]
    with pytest.raises(CommandError, match="between"):
        call_command("access", "evidence", "--from", "9999-12-30", "--to", "9999-12-31")
    with pytest.raises(reviews.ReviewRefused, match="between"):
        reviews.open_review(
            period_start=date(1800, 1, 1), period_end=date(1800, 3, 31), scope="privileged", actor=root
        )


def test_t7_6_and_t7_12_the_evidence_css():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "static/access/css/access.css").read_text()
    assert ".evidence-exports { margin-top: 0; flex: 0 0 auto; }" not in css  # T7-6: may wrap
    assert "a.active { color: var(--primary)" not in css  # T7-12: active text in the body colour


# --- Batch C: the pages ---------------------------------------------------------------

HX = {"HTTP_HX_REQUEST": "true"}


def test_g8_1_t7_4_a_picker_outcome_shows_in_the_card_and_focus_has_a_target(client, root):
    import html

    group = Group.objects.create(name="Finance")
    group.permissions.add(perm("accounts.delete_user"))
    manager = staff_with("um", "accounts.view_user", "accounts.change_user")
    alice = User.objects.create_user("alice", password="p")
    client.force_login(manager)
    body = html.unescape(
        client.post(
            f"/smallstack/access/groups/{group.pk}/members/", {"action": "add", "user": [alice.pk]}, **HX
        ).content.decode()
    )
    card = body.split('id="group-members"', 1)[1]
    assert 'class="messages-container card-messages"' in card and "don't hold" in card
    assert 'hx-swap-oob="true"' not in body  # not sent to the top of the page
    assert 'data-picker-heading' in card


def test_t7_9_changes_sort_by_the_label_people_read(client, root):
    Group.objects.create(name="A")  # group_created, "Group created"
    alice = User.objects.create_user("alice", password="p", is_staff=True)  # user_created, staff_on
    alice.groups.add(Group.objects.get(name="A"))  # group_added, "Added to group"
    client.force_login(root)
    resp = client.get("/smallstack/access/events/?ordering=kind&who=alice")
    labels = [str(e.get_kind_display()) for e in resp.context["page_obj"].object_list]
    assert labels == sorted(labels) and len(labels) >= 3, labels


def test_t7_11_the_members_filter_appears_from_seven(client, root):
    group = Group.objects.create(name="Seven")
    for i in range(7):
        User.objects.create_user(f"m{i}", password="p").groups.add(group)
    client.force_login(root)
    assert 'id="filter-members"' in client.get(f"/smallstack/access/groups/{group.pk}/").content.decode()


def test_t7_13_and_g8_4_the_user_and_declared_group_pages(client, root):
    Group.objects.create(name="Spare")
    alice = User.objects.create_user("alice", password="p")
    client.force_login(root)
    user_page = client.get(f"/smallstack/access/users/{alice.pk}/").content.decode()
    picker = user_page.split('id="pick-groups"', 1)[1].split("</form>", 1)[0]
    assert "data-picker-all" in picker
    declared = Group.objects.get(name="User manager")  # shipped, declared in code, local
    page = client.get(f"/smallstack/access/groups/{declared.pk}/").content.decode()
    assert "groups.py</code>: to have the directory set its members" in page


def test_t7_5_t7_7_t7_10_and_errors_stay_in_the_static_files():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    pickers = (root / "access/static/access/js/pickers.js").read_text()
    assert "words.every(" in pickers  # T7-7: every word must match
    assert "data-picker-heading" in pickers  # T7-4: focus back to the card heading
    dialogs = (root / "access/static/access/js/dialogs.js").read_text()
    assert "f.reset()" in dialogs  # T7-5: a fresh form each time
    css = (root / "access/static/access/css/access.css").read_text()
    users_sub = css.split(".users-table .users-sub", 1)[1].split("\n", 1)[0]
    assert "overflow-wrap: anywhere" not in users_sub  # T7-10
    theme = (root / "smallstack/static/smallstack/js/theme.js").read_text()
    assert "querySelectorAll('.message:not(.error)')" in theme  # G8-1: a refusal stays until closed


# --- Batch D -------------------------------------------------------------------------


def test_t6_9_a_directory_managed_group_with_members_is_made_local_before_deleting(root):
    group = services.create_group("Blog editors", actor=root, source="web:/x/")
    User.objects.create_user("ed", password="p").groups.add(group)
    services.set_directory_role(group, "Blog.Editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="Make it local first"):
        services.delete_group(group, actor=root, source="web:/x/")
    assert group.user_set.count() == 1
    services.set_directory_role(group, "", actor=root, source="web:/x/")
    services.delete_group(group, actor=root, source="web:/x/")
    assert not Group.objects.filter(name="Blog editors").exists()


def test_l_4_the_sync_is_skipped_while_access_migrations_are_behind(monkeypatch, caplog):
    import logging

    from django.apps import apps as global_apps

    from apps.access import apps as access_apps

    real = access_apps._access_migrated
    monkeypatch.setattr(access_apps, "_access_migrated", lambda using: False)
    called = []
    monkeypatch.setattr(registry, "sync_groups", lambda **kw: called.append(1) or {})
    with caplog.at_level(logging.INFO, logger="apps.access.apps"):
        access_apps._sync_groups_after_migrate(global_apps.get_app_config("access"), verbosity=1)
    assert not called and "skipped" in caplog.text
    assert real("default")  # the test database is at its latest


# --- Round 6 gates G9 and G10 ------------------------------------------------------------

GROUP_STAFF = ("auth.add_group", "auth.change_group", "auth.delete_group", "auth.view_group", "accounts.view_user")


def test_g9_8_the_admin_group_form_keeps_the_subset_and_name_rules(client):
    gm = staff_with("g9gm", *GROUP_STAFF)
    team = Group.objects.create(name="Support team")
    gm.groups.add(team)
    client.force_login(gm)
    url = f"/admin/auth/group/{team.pk}/change/"
    assert client.get(url).status_code == 200
    grab = [perm("accounts.change_user").pk, perm("accounts.delete_user").pk]
    client.post(url, {"name": "Support team", "permissions": grab})
    gm = User.objects.get(pk=gm.pk)
    assert not gm.has_perm("accounts.change_user") and not team.permissions.exists()
    # Removing one the editor doesn't hold is refused too (G6-9 on this road).
    other = Group.objects.create(name="Finance")
    other.permissions.add(perm("accounts.delete_user"))
    client.post(f"/admin/auth/group/{other.pk}/change/", {"name": "Finance"})
    assert other.permissions.filter(codename="delete_user").exists()
    # A declared group keeps its name; the name rules apply (G9-2).
    attester = Group.objects.get(name="Access attester")
    client.post(f"/admin/auth/group/{attester.pk}/change/", {"name": "Access attester renamed"})
    assert Group.objects.filter(name="Access attester").exists()
    client.post(url, {"name": "20"})
    client.post("/admin/auth/group/add/", {"name": "support TEAM"})
    assert Group.objects.get(pk=team.pk).name == "Support team"
    assert not Group.objects.filter(name="support TEAM").exists()


def test_g9_8_explorer_builds_its_group_form_from_the_same_rules():
    from django.contrib import admin as django_admin

    from apps.access.group_forms import GroupRulesForm
    from apps.smallstack.form_bridge import _accepts_user

    group_admin = django_admin.site._registry[Group]
    assert group_admin.explorer_form_class is GroupRulesForm and _accepts_user(GroupRulesForm)
    gm = staff_with("g9gm", *GROUP_STAFF)
    team = Group.objects.create(name="Support team")
    form = GroupRulesForm(
        {"name": "Support team", "permissions": [perm("accounts.delete_user").pk]}, instance=team, user=gm
    )
    assert not form.is_valid()
    assert GroupRulesForm({"name": "Team"}, user=None).is_valid() is False  # fails closed without a user


def test_g9_8_admin_will_not_delete_a_declared_group(client, root):
    """A guard, not a revert-proof: the delete was already refused (403) before
    has_delete_permission named declared groups."""
    client.force_login(root)
    attester = Group.objects.get(name="Access attester")
    client.post(f"/admin/auth/group/{attester.pk}/delete/", {"post": "yes"})
    assert Group.objects.filter(pk=attester.pk).exists()


def test_g9_3_declarations_refuse_case_variant_names_and_roles(monkeypatch):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    register_group("Blog editors", permissions=[], app_label="tests", directory_role="Blog.Editors")
    with pytest.raises(ValueError, match="only by case"):
        register_group("BLOG EDITORS", permissions=[], app_label="tests")
    with pytest.raises(ValueError, match="ignoring case"):
        register_group("Writers", permissions=[], app_label="tests", directory_role="blog.editors")


def test_g9_1_a_refused_patch_writes_no_log_line(api, root, caplog):
    import logging

    Group.objects.create(name="Blog editors")
    with caplog.at_level(logging.INFO, logger="apps.access.record"):
        resp = api.patch(
            BASE + "groups/Blog editors/",
            json.dumps({"name": "Blog team", "directory_role": "Has space"}),
            content_type="application/json",
            **bearer(root),
        )
    assert resp.status_code == 400 and "renamed" not in caplog.text


def test_g9_5_a_rename_retitles_pending_membership_requests(root):
    support = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    req = access_approvals.request_membership_change(
        carol, support, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    services.rename_group(support, "Support team", actor=root, source="web:/x/")
    req.refresh_from_db()
    assert req.title == "Add carol to Support team" and req.context["group"] == "Support team"


def test_g9_7_lookalike_names_collide(root):
    services.create_group("Blog editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("Blog editors", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("Blog  editors ", actor=root, source="web:/x/")
    services.create_group("Équipe", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("équipe", actor=root, source="web:/x/")


def test_g9_10_cli_role_wording(root):
    from io import StringIO

    from django.core.management import call_command

    group = services.create_group("Ops", actor=root, source="web:/x/")
    User.objects.create_user("o1", password="p").groups.add(group)
    out = StringIO()
    call_command("access", "group", "role", "Ops", "Ops.All", stdout=out)
    assert "its 1 member keeps it" in out.getvalue()
    out = StringIO()
    call_command("access", "group", "role", "Ops", "", stdout=out)
    assert "its 1 member stays" in out.getvalue()


def test_g10_static_fixes():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assert ".card-messages\")" in (root / "access/static/access/js/pickers.js").read_text()  # G10-1
    assert "scrollIntoView" in (root / "access/static/access/js/pickers.js").read_text()
    evidence = (root / "access/templates/access/evidence.html").read_text()
    cover = evidence.split('<th scope="col">Sheet</th>', 1)[0].rsplit("<table", 1)[0]
    assert cover.rstrip().endswith("contain: inline-size;\">{# a phone scrolls the table, not the page (G10-2) #}")
    components = (root / "smallstack/static/smallstack/css/components.css").read_text()
    active = components.split(".filter-toggle.active {", 1)[1].split("}", 1)[0]
    assert "color: var(--body-fg)" in active  # G10-3
    messages_doc = (root / "smallstack/docs/messages.md").read_text()
    assert "an error stays until it's closed" in messages_doc  # G10-4


# --- Round 6 gate G11 ----------------------------------------------------------------------


def test_g10_3_no_active_filter_pill_is_drawn_in_primary_text():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for css in (root / "access/static/access/css/access.css", root / "smallstack/static/smallstack/css/components.css"):
        for selector, body in re.findall(r"([^{}]*filter-toggle\.active[^{}]*)\{([^}]*)\}", css.read_text()):
            assert not re.search(r"(?<![-\w])color:\s*var\(--primary\)", body), (css.name, selector.strip())


def test_g9_3_a_declaration_adopts_a_page_group_differing_only_by_case(monkeypatch, root):
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))
    page = services.create_group("Blog editors", actor=root, source="web:/x/")
    register_group("BLOG EDITORS", permissions=[], app_label="tests")
    sync_groups()
    assert list(Group.objects.filter(name__iexact="blog editors").values_list("pk", "name")) == [
        (page.pk, "BLOG EDITORS")
    ]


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


def test_g11_3_invisible_and_compatibility_lookalikes_collide(root):
    services.create_group("Équipe", actor=root, source="web:/x/")
    for twin in ("Équipe", "Équ​ipe"):
        with pytest.raises(services.GroupRefused, match="already exists"):
            services.create_group(twin, actor=root, source="web:/x/")
    services.create_group("G11 Support", actor=root, source="web:/x/")
    with pytest.raises(services.GroupRefused, match="already exists"):
        services.create_group("Ｇ１１ Support", actor=root, source="web:/x/")


# G11-7 for a page role is superseded by eval 48's access.E001 design (the page
# role stays); the released code-role case is
# test_eval45_r4_role_sync_and_periods.py::test_g7_3_g11_7_a_released_role_is_recorded_as_the_group_held_it.


def test_g9_10_and_g9_9_wording(client, root):
    group = services.create_group("Ops", actor=root, source="web:/x/")
    User.objects.create_user("o1", password="p").groups.add(group)
    client.force_login(root)
    resp = client.post(f"/smallstack/access/groups/{group.pk}/directory/", {"role": "Ops.All"}, follow=True)
    assert any("Its 1 current member keeps it" in str(m) for m in resp.context["messages"])
    from apps.access import api as access_api

    assert "accounts.view_user" in access_api._WRITE_403["description"]


def test_g11_5_the_heading_clears_the_topbar():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assert "heading.scrollIntoView" in (root / "access/static/access/js/pickers.js").read_text()
    assert "[data-picker-heading] { scroll-margin-top" in (root / "access/static/access/css/access.css").read_text()


# --- The user's review of the pages (after round 6) -------------------------------------


def test_checkboxes_follow_the_dark_theme():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "smallstack/static/smallstack/css/components.css").read_text()
    block = css.split('[data-theme="dark"] :where(.content-wrapper) input[type="checkbox"]', 1)[1].split("}", 1)[0]
    assert "color-scheme: dark" in block


def test_the_permission_check_takes_words_and_suggests_names(client, root):
    alice = User.objects.create_user("alice", password="p")
    client.force_login(root)
    url = f"/smallstack/access/users/{alice.pk}/"
    page = client.get(url).content.decode()
    assert 'list="perm-choices"' in page and '<option value="accounts.change_user">Can change user</option>' in page
    one = client.get(url, {"perm": "change user"})  # one match: checked directly
    assert one.context["perm"] == "accounts.change_user" and one.context["check"] is not None
    assert "may not change user</strong>" in one.content.decode()  # the verdict reads in words
    many = client.get(url, {"perm": "delete"})  # several: offered, not guessed
    assert many.context["check"] is None and len(many.context["perm_matches"]) > 1
    assert "?perm=accounts.delete_user#check" in many.content.decode()
