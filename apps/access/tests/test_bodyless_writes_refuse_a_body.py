"""Gate G1-6 (minors-notes C4): the access REST writes whose path names
everything (membership PUT/DELETE, a group's permission PUT/DELETE, a direct
permission DELETE) dropped a request body silently: ``PUT …/groups/<g>/`` with
``{"expires": "2027-01-01"}`` answered 200, read as "added until 2027". Like
the group create and patch (T1-4), they now refuse it with a 400 naming the
keys, and change nothing."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission

from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db

API = "/smallstack/api/access"


@pytest.fixture
def world(db):
    root = get_user_model().objects.create_superuser("c4-root", "c4@example.com", "pw-123456")
    target = get_user_model().objects.create_user("c4_tgt", "t@example.com", "pw-123456")
    group = Group.objects.create(name="c4-team")
    return Agent(root, access_level="auth"), target, group


def test_membership_put_refuses_a_body_and_adds_nobody(world):
    agent, target, group = world
    resp = agent.rest("PUT", f"{API}/users/c4_tgt/groups/c4-team/", {"expires": "2027-01-01"})
    assert resp.status_code == 400
    text = json.dumps(resp.json())
    assert "expires" in text and "Nothing was changed" in text
    assert not target.groups.filter(pk=group.pk).exists()


def test_membership_put_with_no_body_or_an_empty_one_still_works(world):
    agent, target, group = world
    assert agent.rest("PUT", f"{API}/users/c4_tgt/groups/c4-team/").status_code == 200
    assert target.groups.filter(pk=group.pk).exists()
    assert agent.rest("DELETE", f"{API}/users/c4_tgt/groups/c4-team/", {}).status_code == 200
    assert not target.groups.filter(pk=group.pk).exists()


def test_membership_delete_refuses_a_body_and_keeps_the_member(world):
    agent, target, group = world
    target.groups.add(group)
    resp = agent.rest("DELETE", f"{API}/users/c4_tgt/groups/c4-team/", {"reason": "left"})
    assert resp.status_code == 400 and target.groups.filter(pk=group.pk).exists()


def test_group_permission_put_refuses_a_body(world):
    agent, _, group = world
    resp = agent.rest("PUT", f"{API}/groups/c4-team/permissions/accounts.view_user/", {"until": "2027-01-01"})
    assert resp.status_code == 400 and not group.permissions.exists()


def test_direct_permission_delete_refuses_a_body(world):
    agent, target, _ = world
    perm = Permission.objects.get(content_type__app_label="accounts", codename="view_user")
    target.user_permissions.add(perm)
    resp = agent.rest("DELETE", f"{API}/users/c4_tgt/permissions/accounts.view_user/", {"note": "x"})
    assert resp.status_code == 400 and target.user_permissions.filter(pk=perm.pk).exists()
