"""A CRUDView gate that every surface checks, and a fail-closed rule for the
gates only a page can see.

Mixins gate the HTML pages; REST, MCP, search and ``sc`` don't run them. They
used to translate any ``StaffRequiredMixin`` subclass into a plain ``is_staff``
check, so a mixin that added a ``has_perm`` made the page 403 while any staff
token read and wrote the same rows over the API: a narrowing dropped silently.

* ``required_permission`` (a permission, a list, or a callable) is checked in
  ``has_model_permission``, so the pages, REST, MCP, search and ``sc --user``
  agree by construction.
* A plain ``PermissionRequiredMixin`` is translated the same way.
* A mixin with its own ``test_func`` / ``has_permission`` and no
  ``required_permission`` is refused on every off-page surface, and
  ``smallstack.W003`` names it.
"""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin, UserPassesTestMixin
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command
from django.urls import reverse

from apps.scheduler.views import ScheduledJobCRUDView
from apps.search import registry as search_registry
from apps.smallstack.checks import check_off_page_surfaces_see_the_gate
from apps.smallstack.mixins import StaffRequiredMixin
from apps.smallstack.models import APIToken
from apps.webhooks.models import WebhookReceiver
from apps.webhooks.views import WebhookReceiverCRUDView

pytestmark = pytest.mark.django_db

User = get_user_model()
PERM = "accounts.view_user"  # any real permission; stands in for "calls.view_client_financials"


class FinancialsMixin(StaffRequiredMixin):
    """The downstream's mixin: staff, and one permission more."""

    def test_func(self) -> bool:
        return super().test_func() and self.request.user.has_perm(PERM)


class PermissionMixin(PermissionRequiredMixin):
    permission_required = PERM


@pytest.fixture
def staff():
    return User.objects.create_user("gate-staff", password="p", is_staff=True)


@pytest.fixture
def member(staff):
    """A staff account holding the permission through a group."""
    group = Group.objects.create(name="Financials")
    app_label, codename = PERM.split(".")
    group.permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    user = User.objects.create_user("gate-member", password="p", is_staff=True)
    user.groups.add(group)
    return user


@pytest.fixture
def receiver():
    return WebhookReceiver.objects.create(name="Inbound", slug="inbound")


def _api(client, user, method, path, body=None):
    _token, raw = APIToken.create_token(user=user, name="gate-test")
    kwargs = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}
    if body is not None:
        kwargs.update(data=json.dumps(body), content_type="application/json")
    return getattr(client, method)(path, **kwargs)


def _mcp(tool, args, user):
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context

    ctx = set_context(ToolContext(user=user, token=None))
    try:
        return TOOL_HANDLERS[tool](args)
    finally:
        reset_context(ctx)


def _rest_statuses(client, user, receiver) -> dict[str, int]:
    listing = reverse("webhooks-receivers-api-list")
    detail = reverse("webhooks-receivers-api-detail", kwargs={"pk": receiver.pk})
    return {
        "list": _api(client, user, "get", listing).status_code,
        "detail": _api(client, user, "get", detail).status_code,
        "create": _api(client, user, "post", listing, {"name": "New", "slug": f"new-{user.pk}"}).status_code,
        "patch": _api(client, user, "patch", detail, {"name": "Renamed"}).status_code,
    }


def _search_view():
    return search_registry._search_registry["scheduler.ScheduledJob"]


# --- the bug: a narrowing mixin the API never ran ----------------------------------


def test_a_narrowing_mixin_without_a_declaration_is_refused_on_rest(client, staff, member, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [FinancialsMixin])
    for user in (staff, member):  # nobody: the API can't tell who the mixin admits
        statuses = _rest_statuses(client, user, receiver)
        assert set(statuses.values()) == {403}, statuses
        assert (
            _api(
                client, user, "delete", reverse("webhooks-receivers-api-detail", kwargs={"pk": receiver.pk})
            ).status_code
            == 403
        )
    assert WebhookReceiver.objects.filter(pk=receiver.pk, name="Inbound").exists()
    body = _api(client, member, "get", reverse("webhooks-receivers-api-list")).json()
    assert "FinancialsMixin" in json.dumps(body) and "required_permission" in json.dumps(body)


def test_a_narrowing_mixin_without_a_declaration_is_refused_on_mcp_search_and_sc(staff, member, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [FinancialsMixin])
    for tool, args in [
        ("list_webhook_receivers", {}),
        ("get_webhook_receiver", {"id": receiver.pk}),
        ("delete_webhook_receiver", {"id": receiver.pk}),
    ]:
        assert _mcp(tool, args, member)["error"]["code"] == "not_permitted", tool
    assert WebhookReceiver.objects.filter(pk=receiver.pk).exists()
    with pytest.raises(CommandError, match="FinancialsMixin"):
        call_command("sc", "ls", "webhooks.webhookreceiver", "--user", member.username, stdout=StringIO())

    monkeypatch.setattr(ScheduledJobCRUDView, "mixins", [FinancialsMixin])
    assert not search_registry._user_can_see(_search_view(), member)


def test_the_system_check_names_the_view(monkeypatch):
    assert not [w for w in check_off_page_surfaces_see_the_gate(None) if w.obj is WebhookReceiverCRUDView]
    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [FinancialsMixin])
    warnings = [w for w in check_off_page_surfaces_see_the_gate(None) if w.obj is WebhookReceiverCRUDView]
    assert [w.id for w in warnings] == ["smallstack.W003"]
    assert "FinancialsMixin" in warnings[0].msg
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    assert not [w for w in check_off_page_surfaces_see_the_gate(None) if w.obj is WebhookReceiverCRUDView]


def test_the_framework_ships_no_view_the_check_flags():
    assert check_off_page_surfaces_see_the_gate(None) == []


# --- the fix: required_permission, checked everywhere -------------------------------


@pytest.fixture
def declared(monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [FinancialsMixin])
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    monkeypatch.setattr(ScheduledJobCRUDView, "required_permission", PERM)


def test_rest_refuses_staff_without_the_permission_and_serves_a_member(client, staff, member, receiver, declared):
    detail = reverse("webhooks-receivers-api-detail", kwargs={"pk": receiver.pk})
    assert set(_rest_statuses(client, staff, receiver).values()) == {403}
    assert _api(client, staff, "delete", detail).status_code == 403
    assert WebhookReceiver.objects.get(pk=receiver.pk).name == "Inbound"

    assert _rest_statuses(client, member, receiver) == {"list": 200, "detail": 200, "create": 201, "patch": 200}
    assert _api(client, member, "delete", detail).status_code in (200, 204)
    assert not WebhookReceiver.objects.filter(pk=receiver.pk).exists()


def test_mcp_refuses_staff_without_the_permission_and_serves_a_member(staff, member, receiver, declared):
    assert _mcp("list_webhook_receivers", {}, staff)["error"]["code"] == "not_permitted"
    assert _mcp("get_webhook_receiver", {"id": receiver.pk}, staff)["error"]["code"] == "not_permitted"
    assert "results" in _mcp("list_webhook_receivers", {}, member)
    assert "error" not in _mcp("get_webhook_receiver", {"id": receiver.pk}, member)


def test_search_hides_hits_from_staff_without_the_permission(staff, member, declared):
    assert not search_registry._user_can_see(_search_view(), staff)
    assert search_registry._user_can_see(_search_view(), member)


def test_sc_checks_it_for_a_user(staff, member, receiver, declared):
    # Names what's missing (eval 48 T3-5), not "the view permission" it holds.
    named = r"lacks the permission WebhookReceiverCRUDView requires \(accounts\.view_user\)"
    with pytest.raises(CommandError, match=named):
        call_command("sc", "ls", "webhooks.webhookreceiver", "--user", staff.username, stdout=StringIO())
    out = StringIO()
    call_command("sc", "ls", "webhooks.webhookreceiver", "--user", member.username, stdout=out)
    assert "Inbound" in out.getvalue()


def test_the_page_checks_it_too(client, staff, member, receiver, monkeypatch):
    # Without the downstream's mixin: required_permission alone gates the page.
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    client.force_login(staff)
    assert client.get(reverse("webhooks/receivers-list")).status_code == 403
    client.force_login(member)
    assert client.get(reverse("webhooks/receivers-list")).status_code == 200


def test_a_list_needs_every_permission_and_a_callable_decides(staff, member, monkeypatch):
    from types import SimpleNamespace

    view = WebhookReceiverCRUDView
    monkeypatch.setattr(view, "required_permission", [PERM, "accounts.delete_user"])
    assert not view.passes_required_permission(SimpleNamespace(user=member))
    monkeypatch.setattr(view, "required_permission", lambda request: request.user.username == "gate-member")
    assert view.passes_required_permission(SimpleNamespace(user=member))
    assert not view.passes_required_permission(SimpleNamespace(user=staff))


def test_a_raising_callable_refuses(member, monkeypatch):
    from types import SimpleNamespace

    def broken(request):
        raise RuntimeError("boom")

    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", broken)
    assert not WebhookReceiverCRUDView.passes_required_permission(SimpleNamespace(user=member))


def test_overriding_has_model_permission_counts_as_a_declaration(client, staff, member, receiver, monkeypatch):
    """The workaround downstreams already ship keeps working."""
    view = WebhookReceiverCRUDView
    original = view.has_model_permission.__func__

    def gated(cls, request, action):
        return request.user.has_perm(PERM) and original(cls, request, action)

    monkeypatch.setattr(view, "mixins", [FinancialsMixin])
    monkeypatch.setattr(view, "has_model_permission", classmethod(gated))
    assert view.unevaluated_mixins() == []
    assert _api(client, staff, "get", reverse("webhooks-receivers-api-list")).status_code == 403
    assert _api(client, member, "get", reverse("webhooks-receivers-api-list")).status_code == 200


# --- the mixins the API understands -------------------------------------------------


def test_a_plain_permission_required_mixin_is_translated(client, staff, member, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [LoginRequiredMixin, PermissionMixin])
    assert WebhookReceiverCRUDView.unevaluated_mixins() == []
    assert _api(client, staff, "get", reverse("webhooks-receivers-api-list")).status_code == 403
    assert _api(client, member, "get", reverse("webhooks-receivers-api-list")).status_code == 200


def test_which_mixins_are_unevaluated():
    class Custom(UserPassesTestMixin):
        def test_func(self):
            return True

    class CustomPermission(PermissionRequiredMixin):
        def has_permission(self):
            return True

    class LoginSubclass(LoginRequiredMixin):
        pass

    class StaffSubclass(StaffRequiredMixin):
        pass

    from apps.smallstack.crud import _mixin_narrows_unseen

    assert _mixin_narrows_unseen(FinancialsMixin)
    assert _mixin_narrows_unseen(Custom)
    assert _mixin_narrows_unseen(CustomPermission)
    for known in (LoginRequiredMixin, StaffRequiredMixin, PermissionMixin, LoginSubclass, StaffSubclass):
        assert not _mixin_narrows_unseen(known), known
