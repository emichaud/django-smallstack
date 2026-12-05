"""Explorer asks the model's own CRUDView gate (Test Lab evaluation 48, T3-2).

Explorer builds its own CRUDView per registered model, so it knew nothing of
the app's ``required_permission``: a staff account the app's pages refused read
and edited the same rows in Explorer. Now an Explorer model whose app CRUDView
is gated (``required_permission``, a translated ``PermissionRequiredMixin``,
``model_permissions``, a ``has_model_permission`` override, or a mixin only the
page can run) asks that gate on every Explorer surface: list, detail, edit,
delete, bulk, the index and the Explorer REST/MCP/search it opts into.
``explorer_wider_than_view = True`` on the ModelAdmin opts out. A model whose
app view has no gate behaves as before.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory

from apps.explorer.registry import ExplorerSite
from apps.runbook.models import Runbook
from apps.smallstack.crud import Action
from apps.webhooks.models import WebhookReceiver
from apps.webhooks.views import WebhookReceiverCRUDView

pytestmark = pytest.mark.django_db
User = get_user_model()
PERM = "accounts.view_user"


@pytest.fixture
def staff():
    return User.objects.create_user("xg-staff", password="p", is_staff=True)


@pytest.fixture
def member():
    group = Group.objects.create(name="xg financials")
    app_label, codename = PERM.split(".")
    group.permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    user = User.objects.create_user("xg-member", password="p", is_staff=True)
    user.groups.add(group)
    return user


@pytest.fixture
def receiver():
    return WebhookReceiver.objects.create(name="Inbound", slug="xg-inbound")


def _site(model, admin_class=admin.ModelAdmin, **attrs):
    site = ExplorerSite()
    admin_class = type("XgAdmin", (admin_class,), attrs) if attrs else admin_class
    site.register(model, admin_class, group="Gate")
    site.build_crud_classes()
    return site, site._crud_classes[0]


def _request(user, method="get", data=None):
    request = getattr(RequestFactory(), method)("/", data or {})
    request.user = user
    request._dont_enforce_csrf_checks = True
    return request


def _view(crud, suffix):
    return next(p for p in crud.get_urls() if p.name.endswith(suffix)).callback


def _all_actions(crud, user):
    request = _request(user)
    return {a: crud.has_model_permission(request, a) for a in ("view", "add", "change", "delete")}


@pytest.fixture
def gated(monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)


def test_explorer_refuses_reads_and_writes_the_app_view_refuses(staff, member, receiver, gated):
    site, crud = _site(WebhookReceiver)
    assert set(_all_actions(crud, staff).values()) == {False}
    assert set(_all_actions(crud, member).values()) == {True}
    assert not crud.passes_required_permission(_request(staff))  # what search asks
    assert crud.permitted_actions(_request(staff)) == []

    with pytest.raises(PermissionDenied, match=r"accounts\.view_user"):
        _view(crud, "-list")(_request(staff))
    with pytest.raises(PermissionDenied):
        _view(crud, "-detail")(_request(staff), pk=receiver.pk)
    with pytest.raises(PermissionDenied):
        _view(crud, "-update")(_request(staff, "post", {"name": "Renamed", "slug": "xg-inbound"}), pk=receiver.pk)
    with pytest.raises(PermissionDenied):
        _view(crud, "-delete")(_request(staff, "post"), pk=receiver.pk)
    receiver.refresh_from_db()
    assert receiver.name == "Inbound"

    info = site.get_models()[0]
    assert not site.user_may_view(info, staff)
    assert site.user_may_view(info, member)
    assert site.get_models_for(staff) == []


def test_explorer_rest_asks_the_app_views_gate(client, staff, receiver, gated):
    from apps.smallstack.api import _check_api_permissions

    _site_, crud = _site(WebhookReceiver, explorer_enable_api=True)
    refusal = _check_api_permissions(_request(staff), crud, "GET")
    assert refusal is not None and refusal.status_code == 403
    assert PERM in refusal.content.decode()


def test_model_permissions_on_the_app_view_count(staff, receiver, monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "model_permissions", True)
    _site_, crud = _site(WebhookReceiver)
    assert set(_all_actions(crud, staff).values()) == {False}
    staff.user_permissions.add(Permission.objects.get(codename="view_webhookreceiver"))
    staff = User.objects.get(pk=staff.pk)
    assert _all_actions(crud, staff) == {"view": True, "add": False, "change": False, "delete": False}


def test_explorer_wider_than_view_opts_out(staff, receiver, gated):
    site, crud = _site(WebhookReceiver, explorer_wider_than_view=True)
    assert set(_all_actions(crud, staff).values()) == {True}
    assert site.user_may_view(site.get_models()[0], staff)


def test_an_ungated_app_view_changes_nothing(staff, receiver, settings):
    settings.SMALLSTACK_EXPLORER_MODEL_PERMISSIONS = False
    site, crud = _site(WebhookReceiver)
    assert set(_all_actions(crud, staff).values()) == {True}
    assert crud.permitted_actions(_request(staff)) == list(Action)
    assert site.user_may_view(site.get_models()[0], staff)


def test_a_model_with_no_app_view_changes_nothing(staff, settings):
    settings.SMALLSTACK_EXPLORER_MODEL_PERMISSIONS = False
    Runbook.objects.create(name="Ops", slug="ops")
    site, crud = _site(Runbook)
    assert set(_all_actions(crud, staff).values()) == {True}
    assert site.user_may_view(site.get_models()[0], SimpleNamespace(is_staff=True, is_authenticated=True))
