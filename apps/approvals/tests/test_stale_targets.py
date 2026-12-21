"""An approval is a decision about one state of its target.

Filing records a fingerprint of the target; approving after the target changed
(or was deleted) makes the request ``stale`` and applies nothing. Rejecting is
always allowed: it changes nothing either way. Timestamps a plain save rewrites,
and an account's sign-in fields, don't count as a change; a kind narrows what
does with ``fingerprint=`` or turns the check off with ``False``.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.approvals import services
from apps.approvals.models import ApprovalRequest
from apps.approvals.registry import ApprovalKind, register_kind, unregister

pytestmark = pytest.mark.django_db

User = get_user_model()


def _file(actor, target, kind="test.sample", **kwargs):
    return services.request_approval(actor=actor, kind=kind, title="Rename the group", target=target, **kwargs)


@pytest.fixture
def group():
    return Group.objects.create(name="editors")


@pytest.fixture
def narrow_kind():
    """A kind whose decision depends on the group's name only."""
    calls: list = []
    register_kind(
        ApprovalKind(
            key="test.narrow",
            fingerprint=lambda g: {"name": g.name},
            on_decision=lambda req: calls.append(req.status),
        )
    )
    yield calls
    unregister("test.narrow")


def test_an_unchanged_target_is_approved(requester, staff, sample_kind, group):
    req = _file(requester, group)
    assert len(req.target_fingerprint) == 64
    services.approve(req, actor=staff)
    assert req.status == "approved" and sample_kind.calls == [(req.pk, "approved")]


def test_no_target_records_no_fingerprint(requester, staff, sample_kind):
    req = services.request_approval(actor=requester, kind="test.sample", title="x")
    assert req.target_fingerprint == ""
    services.approve(req, actor=staff)
    assert req.status == "approved"


def test_a_changed_target_makes_the_approval_stale(requester, staff, sample_kind, group):
    req = _file(requester, group)
    Group.objects.filter(pk=group.pk).update(name="admins")
    with pytest.raises(services.TargetChanged, match="editors changed after this request was filed"):
        services.approve(req, actor=staff, note="looks fine")
    req.refresh_from_db()
    assert req.status == "stale" and req.decided_by is None and req.decided_at is not None
    assert "File a new request" in req.decision_note  # the requester reads why
    assert sample_kind.calls == [(req.pk, "stale")]  # the callback sees stale, never approved


def test_a_deleted_target_makes_the_approval_stale(requester, staff, sample_kind, group):
    req = _file(requester, group)
    group.delete()
    with pytest.raises(services.TargetChanged, match="was deleted"):
        services.approve(req, actor=staff)
    assert ApprovalRequest.objects.get(pk=req.pk).status == "stale"


def test_rejecting_a_changed_target_still_rejects(requester, staff, sample_kind, group):
    req = _file(requester, group)
    Group.objects.filter(pk=group.pk).update(name="admins")
    services.reject(req, actor=staff)
    assert req.status == "rejected"


def test_a_save_that_only_moves_timestamps_is_not_a_change(requester, staff, sample_kind):
    other = services.request_approval(actor=requester, kind="test.sample", title="the target")
    req = _file(requester, other)
    other.save()  # rewrites updated_at (auto_now) and nothing else
    services.approve(req, actor=staff)
    assert req.status == "approved"


def test_an_account_signing_in_is_not_a_change(requester, staff, sample_kind):
    member = User.objects.create_user("member", password="p")
    req = _file(requester, member)
    member.last_login = timezone.now()
    member.set_password("rehashed")
    member.save()
    services.approve(req, actor=staff)
    assert req.status == "approved"
    req2 = _file(requester, member)
    User.objects.filter(pk=member.pk).update(is_active=False)
    with pytest.raises(services.TargetChanged):
        services.approve(req2, actor=staff)


def test_a_kind_narrows_what_counts(requester, staff, narrow_kind, group):
    req = _file(requester, group, kind="test.narrow")
    group.permissions.set([])  # not part of its fingerprint
    services.approve(req, actor=staff)
    assert narrow_kind == ["approved"]
    group.refresh_from_db()
    req2 = _file(requester, group, kind="test.narrow")
    Group.objects.filter(pk=group.pk).update(name="admins")
    with pytest.raises(services.TargetChanged):
        services.approve(req2, actor=staff)


def test_a_kind_can_turn_the_check_off(requester, staff, group):
    register_kind(ApprovalKind(key="test.unchecked", fingerprint=False))
    try:
        req = _file(requester, group, kind="test.unchecked")
        assert req.target_fingerprint == ""
        Group.objects.filter(pk=group.pk).update(name="admins")
        services.approve(req, actor=staff)
        assert req.status == "approved"
    finally:
        unregister("test.unchecked")


def test_a_fingerprint_that_fails_at_decision_refuses(requester, staff, group):
    state = {"broken": False}

    def fp(g):
        if state["broken"]:
            raise RuntimeError("boom")
        return {"name": g.name}

    register_kind(ApprovalKind(key="test.fragile", fingerprint=fp))
    try:
        req = _file(requester, group, kind="test.fragile")
        state["broken"] = True
        with pytest.raises(services.TargetChanged):  # fails closed: not approved blind
            services.approve(req, actor=staff)
    finally:
        unregister("test.fragile")


def test_the_fingerprint_is_of_the_stored_row_not_the_callers_instance(requester, staff, sample_kind, group):
    group.name = "unsaved edit"
    req = _file(requester, group)
    services.approve(req, actor=staff)  # the stored row never changed
    assert req.status == "approved"


def test_the_request_page_warns_before_anyone_approves(client, requester, staff, sample_kind, group):
    req = _file(requester, group)
    client.force_login(staff)
    url = f"/smallstack/approvals/requests/{req.pk}/"
    assert "Changed since it was filed" not in client.get(url).content.decode()
    Group.objects.filter(pk=group.pk).update(name="admins")
    html = client.get(url).content.decode()
    assert "Changed since it was filed." in html and "Approving now marks it stale" in html


def test_rest_answers_409_and_mcp_conflict(client, requester, staff, sample_kind, group):
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context
    from apps.smallstack.models import APIToken

    req = _file(requester, group)
    Group.objects.filter(pk=group.pk).update(name="admins")
    _token, raw = APIToken.create_token(user=staff, name="t", access_level="staff")
    resp = client.post(
        f"/smallstack/api/approvals/requests/{req.pk}/decide/",
        {"approved": True},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert resp.status_code == 409 and "changed after" in resp.json()["errors"]["__all__"][0]

    group2 = Group.objects.create(name="viewers")
    req2 = _file(requester, group2)
    Group.objects.filter(pk=group2.pk).update(name="watchers")
    token = set_context(ToolContext(user=staff, token=None))
    try:
        out = TOOL_HANDLERS["decide_approval"]({"id": req2.pk, "approved": True})
    finally:
        reset_context(token)
    assert out["error"]["code"] == "conflict" and "changed after" in out["error"]["message"]


def test_the_check_and_the_approval_it_lets_through_share_one_locked_transaction(
    requester, staff, sample_kind, group, monkeypatch
):
    """T3-6: the target is re-read and compared inside the transaction that runs
    the callback, with its row locked, so a save of the target can't land
    between the check and what the approval applies."""
    from django.db import connection

    from apps.approvals import fingerprint

    req = _file(requester, group)
    depth = len(connection.atomic_blocks)  # the test's own transaction
    seen: dict = {}
    real_change, real_callback = fingerprint.target_change, services._run_callback

    def change(r):
        seen["check"] = connection.atomic_blocks[depth] if len(connection.atomic_blocks) > depth else None
        return real_change(r)

    def callback(r):
        seen["apply"] = connection.atomic_blocks[depth] if len(connection.atomic_blocks) > depth else None
        return real_callback(r)

    monkeypatch.setattr(fingerprint, "target_change", change)
    monkeypatch.setattr(services, "_run_callback", callback)
    locked = []
    real_lock = getattr(services, "_lock_target", lambda r: None)
    monkeypatch.setattr(services, "_lock_target", lambda r: locked.append(r.pk) or real_lock(r), raising=False)
    services.approve(req, actor=staff)
    assert req.status == "approved"
    assert seen["check"] is not None and seen["check"] is seen["apply"]
    assert locked == [req.pk]
