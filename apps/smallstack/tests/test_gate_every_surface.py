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


# --- Eval 48 loop 3 (Coder D) --------------------------------------------------------
#
# G2-2: a related tab dropped the child view's login / staff mixins, so a non-staff
# member read a staff-only child's rows through a parent. B-N1: the tab's rows and
# count ignored the child view's row scoping. G2-6: ``sc --user`` reads skipped the
# staff mixin REST applies. G3-1: the HTML 403 never showed the refusal message.


@pytest.fixture
def nonstaff_member():
    """Not staff, but holds the receipt view permission: passes every permission gate,
    fails only the staff mixin."""
    user = User.objects.create_user("g48d-member", password="p")
    user.user_permissions.add(Permission.objects.get(codename="view_webhookreceipt"))
    return User.objects.get(pk=user.pk)


def _req(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


def test_related_tab_honours_the_child_views_staff_mixin(nonstaff_member, staff):
    """G2-2: WebhookReceiptCRUDView is staff-only; its rows don't show in a parent's tab
    to a non-staff member, whatever the parent's own page lets in."""
    tabs = [t["accessor"] for t in WebhookReceiverCRUDView._visible_related_tabs(_req(nonstaff_member))]
    assert "receipts" not in tabs
    tabs = [t["accessor"] for t in WebhookReceiverCRUDView._visible_related_tabs(_req(staff))]
    assert "receipts" in tabs  # control: staff passes the child's gate


def _scope_to_user(cls, qs, request):
    return qs.filter(body__contains=request.user.username)


def test_related_tab_applies_the_child_views_row_scoping(client, staff, receiver, monkeypatch):
    """B-N1: the child view scopes rows per user; the tab and its count follow it."""
    WebhookReceipt.objects.create(receiver=receiver, body=f"for {staff.username}")
    monkeypatch.setattr(WebhookReceiptCRUDView, "get_list_queryset", classmethod(_scope_to_user))
    client.force_login(staff)
    page = client.get(reverse("webhooks/receivers-detail", kwargs={"pk": receiver.pk}))
    counts = {t["accessor"]: t["count"] for t in page.context["related_tabs"]}
    assert counts["receipts"] == 1
    response = _tab(client, receiver)
    assert response.status_code == 200
    bodies = [r.body for r in response.context["object_list"]]
    assert bodies == [f"for {staff.username}"]
    assert response.context["related_tab_total_count"] == 1
    assert b"secret payload 99999" not in response.content


def test_unscoped_related_tab_rows_are_unchanged(client, staff, receiver):
    """Control for B-N1: an ungated, unscoped child lists every child of the parent."""
    WebhookReceipt.objects.create(receiver=receiver, body="second")
    client.force_login(staff)
    page = client.get(reverse("webhooks/receivers-detail", kwargs={"pk": receiver.pk}))
    counts = {t["accessor"]: t["count"] for t in page.context["related_tabs"]}
    assert counts["receipts"] == 2
    response = _tab(client, receiver)
    assert response.context["related_tab_total_count"] == 2


def _token_with_log(user):
    from apps.activity.models import RequestLog

    token, _raw = APIToken.create_token(user=user, name=f"{user.username}-tok", access_level="readonly")
    RequestLog.objects.create(path="/api/g48d/", method="GET", status_code=200, response_time_ms=1, api_token=token)
    return token


def _token_tab(client, token):
    return client.get(reverse("tokenmgr:tokens-related-tab", kwargs={"pk": token.pk, "accessor": "request_logs"}))


def test_a_parent_declared_tab_follows_the_parent_page(client, monkeypatch):
    """G2-2's exception, stated by the parent: tokenmgr's own-token page shows that token's
    request log to its (non-staff) owner, though RequestLog's only view is staff-only.
    Without the declaration the child's staff mixin holds; another member's token stays 403."""
    from apps.tokenmgr.views import TokenCRUDView

    alice = User.objects.create_user("g48d-alice", password="p")
    bob = User.objects.create_user("g48d-bob", password="p")
    own, bobs = _token_with_log(alice), _token_with_log(bob)
    client.force_login(alice)

    assert TokenCRUDView.related_tabs_follow_parent == ["request_logs"]
    response = _token_tab(client, own)
    assert response.status_code == 200
    assert [r.path for r in response.context["object_list"]] == ["/api/g48d/"]
    assert _token_tab(client, bobs).status_code == 403

    monkeypatch.setattr(TokenCRUDView, "related_tabs_follow_parent", [])
    assert _token_tab(client, own).status_code == 404  # the child's staff mixin now holds


def test_sc_user_reads_apply_the_staff_mixin(nonstaff_member, staff, receiver):
    """G2-6: REST refuses a non-staff user a staff-only view; so does ``sc --user``."""
    receipt = receiver.receipts.first()
    for argv in (["ls", "webhooks.webhookreceipt"], ["get", "webhooks.webhookreceipt", str(receipt.pk)]):
        with pytest.raises(CommandError, match="Staff access required"):
            call_command("sc", *argv, "--user", nonstaff_member.username, stdout=StringIO())
    out = StringIO()
    call_command("sc", "ls", "webhooks.webhookreceipt", "--user", staff.username, stdout=out)
    assert str(receipt.pk) in out.getvalue()  # control


def test_html_403_page_shows_the_refusal(client, staff, monkeypatch):
    """G3-1: the browser 403 shows SmallStack's refusal, naming the permission."""
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)
    client.force_login(staff)
    response = client.get(reverse("webhooks/receivers-list"))
    assert response.status_code == 403
    assert f"WebhookReceiverCRUDView requires ({PERM})" in response.content.decode()


def test_html_403_page_shows_only_deliberate_refusals_escaped(rf):
    from django.contrib.auth.models import AnonymousUser

    from apps.smallstack.error_views import permission_denied
    from apps.smallstack.exceptions import Refusal

    request = rf.get("/")
    request.user = AnonymousUser()
    internal = permission_denied(request, PermissionDenied("db row 42 owned by tenant 7")).content.decode()
    assert "tenant 7" not in internal
    assert "You don't have permission to access this page" in internal  # the generic text
    shown = permission_denied(request, Refusal("<b>You may not</b>")).content.decode()
    assert "&lt;b&gt;You may not&lt;/b&gt;" in shown and "<b>You may not" not in shown
