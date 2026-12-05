"""A dataset repeats its model's CRUDView gate, or says it is wider on purpose.

A ``@dataset`` doesn't go through the model's CRUDView, so a view gated on
``required_permission`` (or a narrowing mixin) refused people on its pages,
REST and MCP while a dataset over the same model served them the rows on
browse, REST, MCP, metrics, dashboards, reports and calendars.

* ``@dataset(required_permission=...)`` is checked in ``user_may_view_model``,
  which every dataset surface asks (``user_may_read`` included), and by the
  calendar's ``can_view``.
* ``datasets.W001`` flags a dataset over a gated model with neither
  ``required_permission`` nor ``wider_than_view=True``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from apps.calendar.core import can_view
from apps.datasets import registry
from apps.datasets.checks import check_datasets_repeat_the_view_gate
from apps.datasets.registry import DatasetDef, dataset, get_def, user_may_read, user_may_view_model
from apps.smallstack.models import APIToken
from apps.webhooks.models import WebhookReceiver
from apps.webhooks.views import WebhookReceiverCRUDView

pytestmark = pytest.mark.django_db

User = get_user_model()
PERM = "accounts.view_user"  # any real permission; stands in for "calls.view_client_financials"
KEY = "test_gated_receivers"


def receivers() -> Any:
    return WebhookReceiver.objects.all()


@pytest.fixture
def staff():
    return User.objects.create_user("ds-gate-staff", password="p", is_staff=True)


@pytest.fixture
def member():
    group = Group.objects.create(name="Receiver readers")
    app_label, codename = PERM.split(".")
    group.permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    user = User.objects.create_user("ds-gate-member", password="p", is_staff=True)
    user.groups.add(group)
    return user


@pytest.fixture
def declare(monkeypatch):
    """Register a dataset over WebhookReceiver for one test."""
    monkeypatch.setattr(registry, "_dataset_registry", dict(registry._dataset_registry))

    def _declare(**kwargs: Any) -> DatasetDef:
        registry._dataset_registry.pop(KEY, None)
        dataset(KEY, enable_api=True, **kwargs)(receivers)
        return get_def(KEY)

    return _declare


@pytest.fixture
def view_gated(monkeypatch):
    monkeypatch.setattr(WebhookReceiverCRUDView, "required_permission", PERM)


def _w001(key: str = KEY) -> list:
    return [w for w in check_datasets_repeat_the_view_gate(None) if w.obj == key]


# --- the gate ---------------------------------------------------------------------


def test_required_permission_gates_every_in_app_read(staff, member, declare):
    dfn = declare(required_permission=PERM)
    assert not user_may_view_model(dfn, staff) and not user_may_read(dfn, staff)
    assert user_may_view_model(dfn, member) and user_may_read(dfn, member)
    assert user_may_view_model(dfn, None)  # a trusted internal call is unchanged


def test_browse_and_rest_follow_it(client, staff, member, declare):
    declare(required_permission=PERM)
    WebhookReceiver.objects.create(name="Inbound", slug="inbound")
    client.force_login(staff)
    assert client.get(reverse("datasets:browse", args=[KEY])).status_code == 403
    client.force_login(member)
    assert client.get(reverse("datasets:browse", args=[KEY])).status_code == 200

    for user, expected in ((staff, 404), (member, 200)):
        _token, raw = APIToken.create_token(user, name="ds-gate")
        resp = client.get(reverse("datasets:rows", args=[KEY]), HTTP_AUTHORIZATION=f"Bearer {raw}")
        assert resp.status_code == expected, user.username


def test_mcp_follows_it(staff, member, declare):
    from apps.datasets.mcp_tools import _caller_may_read
    from apps.mcp.server import ToolContext, reset_context, set_context

    dfn = declare(required_permission=PERM)
    for user, expected in ((staff, False), (member, True)):
        ctx = set_context(ToolContext(user=user, token=None))
        try:
            assert bool(_caller_may_read(dfn)) is expected, user.username
        finally:
            reset_context(ctx)


def test_a_calendar_over_the_dataset_follows_it(staff, member, declare):
    dfn = declare(required_permission=PERM)
    cal: Any = SimpleNamespace(dataset=SimpleNamespace(dfn=dfn), spec=SimpleNamespace(access="staff"))
    assert not can_view(staff, cal)
    assert can_view(member, cal)
    provider_only: Any = SimpleNamespace(dataset=None, spec=SimpleNamespace(access="staff"))
    assert can_view(staff, provider_only)


def test_a_list_or_a_callable_decides_and_a_raising_one_refuses(staff, member, declare):
    dfn = declare(required_permission=[PERM, "accounts.delete_user"])
    assert not user_may_view_model(dfn, member)
    dfn = declare(required_permission=lambda request: request.user.username == "ds-gate-member")
    assert user_may_view_model(dfn, member) and not user_may_view_model(dfn, staff)

    def broken(request: Any) -> bool:
        raise RuntimeError("boom")

    dfn = declare(required_permission=broken)
    assert not user_may_view_model(dfn, member)


def test_required_permission_and_wider_than_view_contradict():
    with pytest.raises(ValueError, match="contradict"):
        dataset("test_both", required_permission=PERM, wider_than_view=True)


# --- datasets.W001 ----------------------------------------------------------------


def test_the_check_flags_a_dataset_over_a_gated_model(declare, view_gated):
    declare()
    warnings = _w001()
    assert [w.id for w in warnings] == ["datasets.W001"]
    assert "WebhookReceiverCRUDView" in warnings[0].msg and "webhooks.WebhookReceiver" in warnings[0].msg


def test_repeating_the_gate_or_saying_wider_silences_it(declare, view_gated):
    declare(required_permission=PERM)
    assert _w001() == []
    declare(wider_than_view=True)
    assert _w001() == []


def test_an_ungated_view_raises_nothing(declare):
    declare()
    assert _w001() == []


def test_a_narrowing_mixin_counts_as_a_gate(declare, monkeypatch):
    from apps.smallstack.mixins import StaffRequiredMixin

    class Narrow(StaffRequiredMixin):
        def test_func(self) -> bool:
            return super().test_func() and self.request.user.has_perm(PERM)

    monkeypatch.setattr(WebhookReceiverCRUDView, "mixins", [Narrow])
    declare()
    assert [w.id for w in _w001()] == ["datasets.W001"]


def test_the_framework_ships_no_dataset_the_check_flags():
    assert check_datasets_repeat_the_view_gate(None) == []
