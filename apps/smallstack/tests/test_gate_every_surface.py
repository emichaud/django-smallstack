"""One gate per model: the CRUDView's gate is what every secondary surface asks.

Test Lab evaluation 48 (T3-1, T3-3, T3-4, T3-5). ``required_permission`` (and a
translated ``PermissionRequiredMixin``) held on the gated view's own pages, REST,
MCP, search and ``sc``, but not:

* T3-1: another view's **related tab** listed the gated model's rows, checking
  only the plain model ``view`` permission, and only when the parent used
  model permissions.
* T3-3: a gate in **view_mixins** held on the page only; REST/MCP/search/``sc``
  never saw it and ``smallstack.W003`` stayed silent.
* T3-4: a mixin narrowing through ``get_test_func`` or ``dispatch`` wasn't
  recognised as narrowing.
* T3-5: the HTML 403 and ``sc`` said "the view permission" when what was
  missing was ``required_permission``.
"""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.smallstack.checks import check_off_page_surfaces_see_the_gate
from apps.smallstack.crud import _mixin_narrows_unseen
from apps.smallstack.mixins import StaffRequiredMixin
from apps.smallstack.models import APIToken
from apps.webhooks.models import WebhookReceipt, WebhookReceiver
from apps.webhooks.views import WebhookReceiptCRUDView, WebhookReceiverCRUDView

pytestmark = pytest.mark.django_db

User = get_user_model()
PERM = "accounts.view_user"  # any real permission; stands in for "app.view_financials"


class PermissionMixin(PermissionRequiredMixin):
    permission_required = PERM


class FinancialsMixin(StaffRequiredMixin):
    def test_func(self) -> bool:
        return super().test_func() and self.request.user.has_perm(PERM)


@pytest.fixture
def staff():
    return User.objects.create_user("g48-staff", password="p", is_staff=True)


@pytest.fixture
def member():
    group = Group.objects.create(name="g48 financials")
    app_label, codename = PERM.split(".")
    group.permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    user = User.objects.create_user("g48-member", password="p", is_staff=True)
    user.groups.add(group)
    return user


@pytest.fixture
def receiver():
    rec = WebhookReceiver.objects.create(name="Inbound", slug="g48-inbound")
    WebhookReceipt.objects.create(receiver=rec, body="secret payload 99999")
    return rec


def _api(client, user, method, path):
    _token, raw = APIToken.create_token(user=user, name="g48")
    return getattr(client, method)(path, HTTP_AUTHORIZATION=f"Bearer {raw}")


def _tab_accessors(client, receiver) -> list[str]:
    page = client.get(reverse("webhooks/receivers-detail", kwargs={"pk": receiver.pk}))
    assert page.status_code == 200
    return [t["accessor"] for t in page.context.get("related_tabs") or []]


def _tab(client, receiver):
    return client.get(reverse("webhooks/receivers-related-tab", kwargs={"pk": receiver.pk, "accessor": "receipts"}))


# --- T3-1: related tabs ask the related model's CRUDView ---------------------------


def test_ungated_related_tab_is_unchanged(client, staff, receiver):
    client.force_login(staff)
    assert "receipts" in _tab_accessors(client, receiver)
    response = _tab(client, receiver)
    assert response.status_code == 200


def test_related_tab_honours_the_related_views_required_permission(client, staff, member, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiptCRUDView, "required_permission", PERM)
    client.force_login(staff)
    assert "receipts" not in _tab_accessors(client, receiver)
    assert _tab(client, receiver).status_code == 404
    client.force_login(member)
    assert "receipts" in _tab_accessors(client, receiver)
    assert _tab(client, receiver).status_code == 200


def test_related_tab_honours_the_related_views_model_permissions(client, staff, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiptCRUDView, "model_permissions", True)
    client.force_login(staff)  # the parent doesn't use model permissions
    assert "receipts" not in _tab_accessors(client, receiver)
    assert _tab(client, receiver).status_code == 404
    staff.user_permissions.add(Permission.objects.get(codename="view_webhookreceipt"))
    client.force_login(User.objects.get(pk=staff.pk))
    assert "receipts" in _tab_accessors(client, receiver)


def test_related_tab_of_a_view_the_off_page_surfaces_refuse_is_hidden(client, member, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiptCRUDView, "mixins", [FinancialsMixin])  # W003: fails closed
    client.force_login(member)
    assert "receipts" not in _tab_accessors(client, receiver)
    assert _tab(client, receiver).status_code == 404


# --- T3-3: view_mixins count -------------------------------------------------------


@pytest.mark.parametrize("gate", [PermissionMixin, FinancialsMixin])
def test_a_gate_in_view_mixins_is_refused_off_the_page(client, staff, member, receiver, monkeypatch, gate):
    from apps.smallstack.crud import Action

    monkeypatch.setattr(WebhookReceiverCRUDView, "view_mixins", {Action.DELETE: [gate]})
    assert WebhookReceiverCRUDView.unevaluated_mixins() == [gate]
    assert WebhookReceiverCRUDView.narrows_access()
    warnings = [w for w in check_off_page_surfaces_see_the_gate(None) if w.obj is WebhookReceiverCRUDView]
    assert [w.id for w in warnings] == ["smallstack.W003"]
    assert "view_mixins" in warnings[0].msg
    detail = reverse("webhooks-receivers-api-detail", kwargs={"pk": receiver.pk})
    for user in (staff, member):
        assert _api(client, user, "get", detail).status_code == 403
        assert _api(client, user, "delete", detail).status_code == 403
    assert WebhookReceiver.objects.filter(pk=receiver.pk).exists()


def test_required_permission_does_not_clear_a_per_action_gate(monkeypatch):
    """required_permission is one gate for every action; a delete-only rule
    in view_mixins says more than it, so it still fails closed."""
    from apps.smallstack.crud import Action

    monkeypatch.setattr(WebhookReceiverCRUDView, "view_mixins", {Action.DELETE: [PermissionMixin]})
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", "accounts.add_user")
    assert WebhookReceiverCRUDView.unevaluated_mixins() == [PermissionMixin]


def test_overriding_has_model_permission_states_the_per_action_gate(client, staff, member, receiver, monkeypatch):
    from apps.smallstack.crud import Action

    view = WebhookReceiverCRUDView
    original = view.has_model_permission.__func__

    def gated(cls, request, action):
        if action == "delete" and not request.user.has_perm(PERM):
            return False
        return original(cls, request, action)

    monkeypatch.setattr(view, "view_mixins", {Action.DELETE: [PermissionMixin]})
    monkeypatch.setattr(view, "has_model_permission", classmethod(gated))
    assert view.unevaluated_mixins() == []
    detail = reverse("webhooks-receivers-api-detail", kwargs={"pk": receiver.pk})
    assert _api(client, staff, "get", detail).status_code == 200
    assert _api(client, staff, "delete", detail).status_code == 403
    assert WebhookReceiver.objects.filter(pk=receiver.pk).exists()


def test_shipped_view_mixins_do_not_narrow():
    assert check_off_page_surfaces_see_the_gate(None) == []


# --- T3-4: get_test_func and dispatch ----------------------------------------------


class GetTestFuncMixin(StaffRequiredMixin):
    def get_test_func(self):
        return lambda: self.request.user.has_perm(PERM)


class DispatchMixin:
    def dispatch(self, request, *args, **kwargs):
        if not request.user.has_perm(PERM):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class DeclaredNeutralDispatchMixin:
    narrows_access = False

    def dispatch(self, request, *args, **kwargs):
        request.g48_seen = True
        return super().dispatch(request, *args, **kwargs)


def test_get_test_func_and_dispatch_overrides_narrow():
    assert _mixin_narrows_unseen(GetTestFuncMixin)
    assert _mixin_narrows_unseen(DispatchMixin)
    assert not _mixin_narrows_unseen(DeclaredNeutralDispatchMixin)

    class SaysItNarrows:
        narrows_access = True

    assert _mixin_narrows_unseen(SaysItNarrows)


@pytest.mark.parametrize("mixin", [GetTestFuncMixin, DispatchMixin])
def test_a_dispatch_or_get_test_func_gate_is_refused_on_rest(client, member, receiver, monkeypatch, mixin):
    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [StaffRequiredMixin, mixin])
    assert _api(client, member, "get", reverse("webhooks-receivers-api-list")).status_code == 403
    body = _api(client, member, "get", reverse("webhooks-receivers-api-list")).json()
    assert mixin.__name__ in json.dumps(body)


# --- T3-5: the refusal names the permission ----------------------------------------


def test_html_403_names_the_required_permission(staff, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    request = RequestFactory().get(reverse("webhooks/receivers-list"))
    request.user = staff
    view = resolve(reverse("webhooks/receivers-list")).func
    with pytest.raises(PermissionDenied) as exc:
        view(request)
    assert PERM in str(exc.value)
    assert "view permission" not in str(exc.value)


def test_sc_refusal_names_the_required_permission(staff, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    with pytest.raises(CommandError, match=PERM.replace(".", r"\.")):
        call_command("sc", "ls", "webhooks.webhookreceiver", "--user", staff.username, stdout=StringIO())
    with pytest.raises(CommandError, match=PERM.replace(".", r"\.")):
        call_command(
            "sc",
            "set",
            "webhooks.webhookreceiver",
            str(receiver.pk),
            "--name=Renamed",
            "--user",
            staff.username,
            stdout=StringIO(),
        )
    assert WebhookReceiver.objects.get(pk=receiver.pk).name == "Inbound"


def test_rest_and_mcp_name_the_required_permission(client, staff, receiver, monkeypatch):
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context

    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    body = _api(client, staff, "get", reverse("webhooks-receivers-api-list")).json()
    assert PERM in json.dumps(body)
    ctx = set_context(ToolContext(user=staff, token=None))
    try:
        out = TOOL_HANDLERS["list_webhook_receivers"]({})
    finally:
        reset_context(ctx)
    assert out["error"]["code"] == "not_permitted" and PERM in out["error"]["message"]


def test_a_callable_gate_is_named_by_its_view(staff, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", lambda request: False)
    request = RequestFactory().get("/")
    request.user = staff
    assert "WebhookReceiverCRUDView" in WebhookReceiverCRUDView.missing_permission(request)
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", lambda request: True)
    assert WebhookReceiverCRUDView.missing_permission(request) is None
