"""A group-limited token's refusals say it is the token, and what it lacks
(evaluation 56, T3-3, T3-4): an agent must be able to tell "my token's groups
don't grant this" from "my account can't do this"."""

from __future__ import annotations

import json

import pytest
from django.test import Client

from apps.access import services

from .test_token_groups import acting, bearer, limited, make_group, root, staff  # noqa: F401

pytestmark = pytest.mark.django_db

JOB = "scheduler.view_scheduledjob"


# --- T3-4: CRUDView REST routes ---------------------------------------------------


def test_crud_rest_refusal_names_the_permission_the_token_lacks(root):  # noqa: F811
    _, raw = limited(root, make_group("Jobs", JOB))
    resp = Client().post(
        "/smallstack/api/webhooks/endpoints/", json.dumps({}), content_type="application/json", **bearer(raw)
    )
    assert resp.status_code == 403
    assert resp.json()["errors"]["__all__"] == ["This token's groups don't grant webhooks.add_webhookendpoint"]
    assert resp.json()["code"] == "permission_denied"


def test_crud_rest_read_refusal_names_the_permission(root):  # noqa: F811
    _, raw = limited(root, make_group("Jobs", JOB))
    resp = Client().get("/smallstack/api/blog/posts/", **bearer(raw))
    assert resp.status_code == 403
    assert "This token's groups don't grant smallstack_blog.view_post" in resp.json()["errors"]["__all__"][0]


# --- T3-3: membership refusals --------------------------------------------------


@pytest.fixture
def manager_and_target(staff):  # noqa: F811
    managing = make_group("C2 managing", services.CHANGE_MEMBERSHIP, services.READ_ACCESS)
    target = make_group("C2 target", JOB)
    staff.groups.add(managing, target)
    return staff, managing, target


def test_membership_refusal_blames_the_token_not_the_account(manager_and_target):
    manager, managing, target = manager_and_target
    assert services.membership_refusal(manager, target, True) == ""  # the account may
    _, raw = limited(manager, managing)
    refusal = services.membership_refusal(acting(raw), target, True)
    assert refusal
    assert "This token's groups don't grant" in refusal
    assert JOB in refusal
    assert "they don't hold" not in refusal


def test_membership_refusal_names_change_membership_the_token_lacks(manager_and_target):
    manager, managing, target = manager_and_target
    readers = make_group("C2 readers", services.READ_ACCESS)
    manager.groups.add(readers)
    _, raw = limited(manager, readers)
    refusal = services.membership_refusal(acting(raw), target, False)
    assert refusal == f"This token's groups don't grant {services.CHANGE_MEMBERSHIP}, which changing membership needs."


def test_membership_refusal_names_read_access_the_token_lacks(manager_and_target):
    manager, managing, target = manager_and_target
    changers = make_group("C2 changers", services.CHANGE_MEMBERSHIP)
    manager.groups.add(changers)
    _, raw = limited(manager, changers)
    refusal = services.membership_refusal(acting(raw), target, False)
    assert refusal.startswith(f"This token's groups don't grant {services.READ_ACCESS}")


def test_membership_refusal_for_the_account_is_unchanged(staff):  # noqa: F811
    target = make_group("C2 target2", JOB)
    staff.groups.add(make_group("C2 m2", services.CHANGE_MEMBERSHIP, services.READ_ACCESS))
    refusal = services.membership_refusal(staff, target, True)
    assert "they don't hold" in refusal and "token" not in refusal
