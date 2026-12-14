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


# --- Round 2 (gate G1) ---------------------------------------------------------------
# G1-4: the read bar (accounts.view_user) on group writes holds in Django admin
# and Explorer too, as on the Access pages, REST and the CLI.

BLIND = ("auth.view_group", "auth.add_group", "auth.change_group", "auth.delete_group")  # no accounts.view_user


@pytest.fixture
def blind_explorer(client, settings):
    settings.ROOT_URLCONF = "apps.access.tests.explorer_group_urls"
    blind = staff_with("gn", *BLIND)
    client.force_login(blind)
    return client


def test_g1_4_explorer_refuses_group_writes_without_the_read_bar(blind_explorer):
    client = blind_explorer
    client.post(f"{EXPLORER}new/", {"name": "Made blind"})
    assert not Group.objects.filter(name="Made blind").exists()
    victim = Group.objects.create(name="Victim")
    client.post(f"{EXPLORER}{victim.pk}/edit/", {"name": "Renamed blind"})
    client.post(f"{EXPLORER}{victim.pk}/delete/")
    client.post(f"{EXPLORER}bulk/", {"action": "delete", "ids": [victim.pk]})
    assert Group.objects.get(pk=victim.pk).name == "Victim"


def test_g1_4_admin_refuses_group_writes_without_the_read_bar(client):
    client.force_login(staff_with("gn", *BLIND))
    client.post("/admin/auth/group/add/", {"name": "Made blind"})
    assert not Group.objects.filter(name="Made blind").exists()
    victim = Group.objects.create(name="Victim")
    client.post(f"/admin/auth/group/{victim.pk}/change/", {"name": "Renamed blind"})
    client.post(f"/admin/auth/group/{victim.pk}/delete/", {"post": "yes"})
    client.post(
        "/admin/auth/group/", {"action": "delete_selected", "_selected_action": [victim.pk], "post": "yes"}
    )
    assert Group.objects.get(pk=victim.pk).name == "Victim"


def test_g1_4_the_rules_form_refuses_without_the_read_bar():
    from apps.access.group_forms import GroupRulesForm

    form = GroupRulesForm({"name": "Made blind"}, user=staff_with("gn", *BLIND))
    assert not form.is_valid() and "accounts.view_user" in str(form.errors)


def test_g1_4_admin_and_explorer_still_work_with_the_read_bar(client):
    client.force_login(staff_with("ge", *EDITOR))
    client.post("/admin/auth/group/add/", {"name": "Made sighted"})
    assert Group.objects.filter(name="Made sighted").exists()


# G1-5: a legacy request whose name a different group took (the original
# deleted, another renamed into the name) is not trusted.


def test_g1_5_a_name_renamed_into_after_the_original_was_deleted_is_refused(root):
    from apps.approvals import services as approvals

    original = Group.objects.create(name="Support")
    carol = User.objects.create_user("carol", password="p")
    req = legacy_request(carol, original)
    services.delete_group(original, actor=root, source="web:/x/")
    strong = services.create_group("Strong", actor=root, source="web:/x/")
    strong.permissions.add(perm("accounts.change_user"))
    services.rename_group(strong, "Support", actor=root, source="web:/x/")
    run_backfill()
    req.refresh_from_db()
    assert "group_id" not in req.context
    with pytest.raises(approvals.ApprovalError, match="since then"):
        approvals.approve(req, actor=root)
    assert not strong.user_set.exists()


def test_g1_5_a_deleted_original_alone_is_refused_too(root):
    from apps.access import approvals as access_approvals

    original = Group.objects.create(name="Support")
    req = legacy_request(User.objects.create_user("carol", password="p"), original)
    services.delete_group(original, actor=root, source="web:/x/")
    assert "deleted" in access_approvals.proposal(req)["problem"]


# G1-8 / G1-9: the script rule reads the name as uniqueness does (after NFKC),
# and Greek letters that don't look like Latin ones are symbols, not a script.


@pytest.mark.parametrize("name", ["g1a_с\U0001d432\U0001d42b", "g1a_р\U0001d41a\U0001d432", "g1a_сｙｒ"])
def test_g1_8_a_word_mixing_scripts_after_nfkc_is_refused(root, name):
    with pytest.raises(services.GroupRefused, match="mixes"):
        services.create_group(name, actor=root, source="web:/x/")


@pytest.mark.parametrize("name", ["μService", "µService", "Ωmega", "Δteam", "λ-calc", "Kubernetes-Ω"])
def test_g1_9_greek_symbols_in_a_latin_word_are_allowed(root, name):
    assert services.create_group(name, actor=root, source="web:/x/")


def test_g1_9_a_greek_lookalike_is_refused_and_named(root):
    with pytest.raises(services.GroupRefused, match="'Α' is GREEK"):
        services.create_group("Αdmins", actor=root, source="web:/x/")


# The T2-4 class: '$' also matches before a trailing newline.


def test_a_role_key_pattern_refuses_a_trailing_newline():
    assert registry.DIRECTORY_ROLE_PATTERN.match("Blog.Editors")
    assert not registry.DIRECTORY_ROLE_PATTERN.match("Blog.Editors\n")


# --- Round 3 (gate G2) ---------------------------------------------------------------
# G2-1: membership writes need the read bar (accounts.view_user) on every road,
# as REST already asked and group writes do (T3-5, G1-4).

CHANGER = ("accounts.change_user", "auth.view_group")  # no accounts.view_user


@pytest.fixture
def plain_and_member():
    return Group.objects.create(name="Plain"), User.objects.create_user("member", password="p")


def test_g2_1_the_access_page_posts_refuse_membership_writes_without_the_read_bar(client, plain_and_member):
    plain, member = plain_and_member
    client.force_login(staff_with("cu", *CHANGER))
    resp = client.post(f"/smallstack/access/groups/{plain.pk}/members/", {"action": "add", "user": [member.pk]})
    assert resp.status_code == 403
    resp = client.post(f"/smallstack/access/users/{member.pk}/groups/", {"action": "add", "group": [plain.pk]})
    assert resp.status_code == 403
    assert not member.groups.exists()
    member.groups.add(plain)
    client.post(f"/smallstack/access/groups/{plain.pk}/members/", {"action": "remove", "user": [member.pk]})
    client.post(f"/smallstack/access/users/{member.pk}/groups/", {"action": "remove", "group": [plain.pk]})
    assert member.groups.filter(pk=plain.pk).exists()


def test_g2_1_set_membership_refuses_without_the_read_bar(plain_and_member):
    plain, member = plain_and_member
    with pytest.raises(services.MembershipRefused, match="accounts.view_user"):
        services.set_membership(member, plain, True, actor=staff_with("cu", *CHANGER), source="test")


def test_g2_1_the_cli_refuses_membership_writes_without_the_read_bar(plain_and_member):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    plain, member = plain_and_member
    staff_with("cu", *CHANGER)
    with pytest.raises(CommandError, match="accounts.view_user"):
        call_command("access", "grant", "member", "Plain", "--user", "cu")
    assert not member.groups.exists()


def test_g2_1_an_approver_without_the_read_bar_cannot_decide(plain_and_member):
    from apps.access import approvals as access_approvals
    from apps.approvals import services as approvals

    plain, member = plain_and_member
    agent = staff_with("agent", "accounts.view_user")
    req = access_approvals.request_membership_change(member, plain, True, actor=agent, reason="x")
    blind = staff_with("cu", *CHANGER)
    assert not access_approvals.MEMBERSHIP_KIND.can_decide(blind, req)
    with pytest.raises(approvals.ApprovalError):
        approvals.approve(req, actor=blind)
    assert not member.groups.exists()


def test_g2_1_a_requester_without_the_read_bar_may_still_propose(plain_and_member):
    """Filing changes nothing; the approver, who acts, needs the bar."""
    from apps.access import approvals as access_approvals

    plain, member = plain_and_member
    req = access_approvals.request_membership_change(
        member, plain, True, actor=staff_with("agent", "auth.view_group"), reason="x"
    )
    assert req.status == "pending"


# --- Round 4 (gate G4) ---------------------------------------------------------------
# G4-2: an approver refused for lacking the read bar is told why, on every
# surface, without the membership details they can't read.

BAR_REASON = "accounts.view_user"


@pytest.fixture
def blind_approver_and_request(plain_and_member):
    from apps.access import approvals as access_approvals

    plain, member = plain_and_member
    req = access_approvals.request_membership_change(
        member, plain, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    return staff_with("cu", *CHANGER), req


def test_g4_2_the_service_names_the_read_bar(blind_approver_and_request):
    from apps.approvals import services as approvals

    blind, req = blind_approver_and_request
    with pytest.raises(approvals.NotEligible, match=BAR_REASON) as exc:
        approvals.approve(req, actor=blind)
    said = str(exc.value)
    assert "member " not in said and "Plain" not in said  # names neither the account nor the group


@pytest.fixture
def reader_approver_and_request(plain_and_member):
    """Since seeing a membership request needs the read bar, the approver who
    sees it but may not decide is a reader without accounts.change_user."""
    from apps.access import approvals as access_approvals

    plain, member = plain_and_member
    req = access_approvals.request_membership_change(
        member, plain, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    return staff_with("ro", "accounts.view_user", "auth.view_group"), req


CHANGE_REASON = "needs accounts.change_user"


def test_g4_2_rest_names_the_missing_permission(client, reader_approver_and_request):
    import json

    from apps.smallstack.models import APIToken

    blind, req = reader_approver_and_request
    _token, raw = APIToken.create_token(user=blind, name="t", access_level="auth")
    resp = client.post(
        f"/smallstack/api/approvals/requests/{req.pk}/decide/",
        json.dumps({"approved": True}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert resp.status_code == 403 and CHANGE_REASON in resp.content.decode()


def test_g4_2_the_web_decide_and_the_page_say_why(client, reader_approver_and_request):
    blind, req = reader_approver_and_request
    client.force_login(blind)
    resp = client.post(f"/smallstack/approvals/requests/{req.pk}/decide/", {"decision": "approve"}, follow=True)
    assert any(CHANGE_REASON in str(m) for m in resp.context["messages"])
    page = client.get(f"/smallstack/approvals/requests/{req.pk}/").content.decode()
    assert CHANGE_REASON in page and 'value="approve"' not in page
    req.refresh_from_db()
    assert req.status == "pending"


def test_g4_2_the_embedded_approval_card_says_why(rf, reader_approver_and_request):
    from django.template import Context, Template

    blind, req = reader_approver_and_request
    request = rf.get("/")
    request.user = blind
    card = Template("{% load approvals_tags %}{% approval_card req %}")
    html = card.render(Context({"req": req, "request": request}))
    assert CHANGE_REASON in html and 'name="decision"' not in html


# The owner's decision after G4-2: seeing an access.membership request's details
# needs accounts.view_user (change_user alone no longer does). The requester
# keeps their own.


@pytest.fixture
def membership_request(plain_and_member):
    from apps.access import approvals as access_approvals

    plain, member = plain_and_member
    agent = staff_with("agent", "auth.view_group")  # files without the read bar (E-dec 2)
    return access_approvals.request_membership_change(member, plain, True, actor=agent, reason="x"), agent


def test_view_needs_the_read_bar_on_every_read_surface(client, membership_request):
    import json

    from apps.approvals import permissions as approval_permissions
    from apps.approvals.models import ApprovalRequest
    from apps.smallstack.models import APIToken

    req, _agent = membership_request
    blind = staff_with("cu", *CHANGER)
    assert not approval_permissions.can_view(blind, req)
    assert not approval_permissions.viewable_requests(blind, ApprovalRequest.objects.all()).filter(pk=req.pk).exists()
    client.force_login(blind)
    assert client.get(f"/smallstack/approvals/requests/{req.pk}/").status_code == 404
    assert req.title not in client.get("/smallstack/approvals/requests/").content.decode()
    _token, raw = APIToken.create_token(user=blind, name="t", access_level="auth")
    auth = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}
    assert client.get(f"/smallstack/api/approvals/requests/{req.pk}/", **auth).status_code == 404
    listed = client.get("/smallstack/api/approvals/requests/", **auth).content.decode()
    assert req.title not in listed and json.loads(listed)


def test_view_the_requester_and_a_reader_still_see_it(client, membership_request):
    from apps.approvals import permissions as approval_permissions

    req, agent = membership_request
    assert approval_permissions.can_view(agent, req)  # their own request
    assert approval_permissions.can_view(staff_with("reader", "accounts.view_user"), req)


def test_view_the_embedded_card_shows_nothing_without_the_read_bar(rf, membership_request):
    from django.template import Context, Template

    req, _agent = membership_request
    request = rf.get("/")
    request.user = staff_with("cu", *CHANGER)
    card = Template("{% load approvals_tags %}{% approval_card req %}")
    assert card.render(Context({"req": req, "request": request})).strip() == ""


def test_view_a_notice_already_sent_to_someone_without_the_read_bar_is_redacted(membership_request):
    import importlib

    from django.apps import apps as global_apps

    from apps.notifications.models import Notification

    req, agent = membership_request
    blind = staff_with("cu", *CHANGER)
    reader = staff_with("reader", "accounts.view_user")
    key = f"approvals.request:{req.pk}"
    for user in (blind, reader, agent):
        Notification.objects.create(
            recipient=user, title=f"Approval needed: {req.title}", message="Change group membership",
            url=f"/smallstack/approvals/requests/{req.pk}/", kind="approvals.requested", subject_key=key,
        )
    migration = importlib.import_module("apps.access.migrations.0011_membership_notices_need_the_read_bar")
    migration.redact(global_apps, None)
    hidden = Notification.objects.get(recipient=blind)
    assert "Plain" not in hidden.title and hidden.url == "" and hidden.message == ""
    assert Notification.objects.get(recipient=reader).title.endswith(req.title)
    assert Notification.objects.get(recipient=agent).title.endswith(req.title)


# --- Round 5 (gate G5) ---------------------------------------------------------------
# G5-1: webhook deliveries carried a membership request in full to any endpoint,
# and the deliveries pages show stored payloads to every staff account. A
# request whose kind narrows who may see it is now sent (and stored) without
# its details.


@pytest.fixture
def approvals_endpoint():
    from unittest import mock

    from apps.webhooks.models import WebhookEndpoint

    owner = staff_with("plain")  # staff, no permissions
    ep = WebhookEndpoint.objects.create(
        name="hook", target_url="https://example.com/hook", event_filter=["smallstack_approvals.*"], owner=owner
    )
    with mock.patch("apps.webhooks.services._enqueue_delivery"):
        yield ep, owner


def test_g5_1_a_membership_request_event_carries_no_details(approvals_endpoint, plain_and_member, client):
    import json

    from apps.access import approvals as access_approvals
    from apps.smallstack.models import APIToken
    from apps.webhooks.models import WebhookDelivery

    ep, owner = approvals_endpoint
    plain, member = plain_and_member
    plain.name = "SECRETGRP"
    plain.save()
    req = access_approvals.request_membership_change(
        member, plain, True, actor=staff_with("agent", "accounts.view_user"), reason="SECRETREASON"
    )
    delivery = WebhookDelivery.objects.filter(endpoint=ep).latest("pk")
    stored = json.dumps(delivery.payload)
    assert "SECRETGRP" not in stored and "SECRETREASON" not in stored
    assert "target_repr" not in delivery.payload["data"] and delivery.payload["data"]["restricted"] is True
    assert delivery.payload["data"]["id"] == req.pk and delivery.payload["data"]["kind"] == "access.membership"
    # ...and so nothing to read on the deliveries surfaces either.
    _token, raw = APIToken.create_token(user=owner, name="t", access_level="staff")
    body = client.get(f"/smallstack/api/webhooks/deliveries/{delivery.pk}/", HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert "SECRETGRP" not in body.content.decode()


def test_g5_1_an_unrestricted_kind_keeps_its_payload(approvals_endpoint, root):
    from apps.approvals import services as approvals
    from apps.approvals.registry import ApprovalKind, register_kind, unregister
    from apps.webhooks.models import WebhookDelivery

    ep, _owner = approvals_endpoint
    register_kind(ApprovalKind(key="test.open"))
    try:
        approvals.request_approval(kind="test.open", title="OPENTITLE", actor=root)
        assert WebhookDelivery.objects.filter(endpoint=ep).latest("pk").payload["data"]["title"] == "OPENTITLE"
    finally:
        unregister("test.open")


def test_g5_1_deliveries_stored_before_are_redacted(approvals_endpoint, plain_and_member):
    import importlib

    from django.apps import apps as global_apps

    from apps.access import approvals as access_approvals
    from apps.webhooks.models import WebhookDelivery

    ep, _owner = approvals_endpoint
    plain, member = plain_and_member
    req = access_approvals.request_membership_change(
        member, plain, True, actor=staff_with("agent", "accounts.view_user"), reason="OLDREASON"
    )
    old = WebhookDelivery.objects.create(
        endpoint=ep,
        event_type="smallstack_approvals.approvalrequest.created",
        payload={
            "event": "x",
            "id": req.pk,
            "data": {"id": req.pk, "kind": "access.membership", "description": "OLDREASON"},
        },
    )
    migration = importlib.import_module("apps.approvals.migrations.0003_restricted_kind_webhook_payloads")
    migration.redact(global_apps, None)
    old.refresh_from_db()
    assert "OLDREASON" not in str(old.payload) and old.payload["data"]["id"] == req.pk


# --- Round 6 (gate G7) ---------------------------------------------------------------


def test_g7_1_the_signed_review_payload_carries_no_details():
    """access.review.signed goes to endpoints any staff account configures and
    is stored where any staff account reads it: only id, scope, period, status
    and when it was signed."""
    from datetime import date

    from apps.access import cadence
    from apps.access.models import AccessReview

    review = AccessReview.objects.create(
        period_start=date(2026, 7, 1), period_end=date(2026, 9, 30), scope="staff", note="SECRETNOTE",
        signed_by_label="SECRETSIGNER", signed_name="Secret Signer", status="signed",
    )
    data = cadence.signed_payload(review, "5f3b2a7e-0000-4000-8000-000000000000")["data"]
    assert "SECRETNOTE" not in str(data) and "SECRETSIGNER" not in str(data) and "Secret Signer" not in str(data)
    assert data["id"] == review.pk and data["restricted"] is True and "summary" not in data


def test_g7_1_signed_review_deliveries_stored_before_are_cut():
    import importlib
    from unittest import mock

    from django.apps import apps as global_apps

    from apps.webhooks.models import WebhookDelivery, WebhookEndpoint

    with mock.patch("apps.webhooks.services._enqueue_delivery"):
        ep = WebhookEndpoint.objects.create(name="h", target_url="https://example.com/h", event_filter=["*"])
        old = WebhookDelivery.objects.create(
            endpoint=ep,
            event_type="access.review.signed",
            payload={"event": "access.review.signed", "id": 3, "data": {"id": 3, "status": "signed", "note": "OLD"}},
        )
    importlib.import_module("apps.access.migrations.0012_signed_review_webhook_payloads").redact(global_apps, None)
    old.refresh_from_db()
    assert "OLD" not in str(old.payload) and old.payload["data"] == {"id": 3, "status": "signed", "restricted": True}


def test_g7_4_an_assignee_fallback_logs_no_title(caplog, plain_and_member):
    import logging

    from apps.access import approvals as access_approvals
    from apps.approvals import emails

    plain, member = plain_and_member
    plain.name = "SECRETGRP"
    plain.save()
    req = access_approvals.request_membership_change(
        member, plain, False, actor=staff_with("agent", "accounts.view_user"), reason="x"
    )
    gone = User.objects.create_user("gone", password="p", is_active=False)
    req.assignees.add(gone)
    with caplog.at_level(logging.WARNING, logger="apps.approvals.emails"):
        emails.approver_users(req)
    assert "routed" in caplog.text and "SECRETGRP" not in caplog.text and str(req.pk) in caplog.text


def test_g7_5_cli_rename_refuses_before_any_lookup():
    from django.core.management import call_command
    from django.core.management.base import CommandError

    Group.objects.create(name="SECRETGROUP")
    staff_with("gn", *BLIND)
    with pytest.raises(CommandError) as exc:
        call_command("access", "group", "rename", "no_such", "x", "--user", "gn")
    assert "accounts.view_user" in str(exc.value) and "SECRETGROUP" not in str(exc.value)


# --- Round 7 (gate G9) ---------------------------------------------------------------
# G9-2: a failed notice or email about an approval request is logged by kind
# and subject, not by its title ("Add <user> to <group>"): the log viewer is
# open to every staff account.


def test_g9_2_a_failed_notice_logs_no_title(caplog, plain_and_member, django_capture_on_commit_callbacks):
    import logging
    from unittest import mock

    from apps.access import approvals as access_approvals
    from apps.notifications.models import Notification

    plain, member = plain_and_member
    plain.name = "NOTIFYSECRET"
    plain.save()
    staff_with("reader", "accounts.view_user", "accounts.change_user")  # an approver, so a notice is written
    with mock.patch.object(Notification.objects, "bulk_create", side_effect=RuntimeError("db down")):
        with caplog.at_level(logging.ERROR, logger="apps.notifications.services"), django_capture_on_commit_callbacks(
            execute=True
        ):
            req = access_approvals.request_membership_change(
                member, plain, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
            )
    assert "notify" in caplog.text and "NOTIFYSECRET" not in caplog.text
    assert f"approvals.request:{req.pk}" in caplog.text


def test_g9_2_a_failed_email_logs_no_title(caplog, plain_and_member, settings):
    import logging
    from unittest import mock

    from apps.access import approvals as access_approvals
    from apps.approvals import emails

    plain, member = plain_and_member
    plain.name = "MAILSECRET"
    plain.save()
    User.objects.filter(username="member").update(email="m@example.com")
    staff_with("reader", "accounts.view_user", "accounts.change_user")
    User.objects.filter(username="reader").update(email="r@example.com")
    with mock.patch("apps.approvals.receivers._enqueue"):
        req = access_approvals.request_membership_change(
            member, plain, True, actor=staff_with("agent", "accounts.view_user"), reason="x"
        )
    with mock.patch("apps.accounts.emails.send_branded_email", side_effect=RuntimeError("smtp down")):
        with caplog.at_level(logging.ERROR, logger="apps.approvals.emails"):
            emails.send_requested(req.pk)
    assert "email" in caplog.text and "MAILSECRET" not in caplog.text and str(req.pk) in caplog.text
