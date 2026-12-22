"""Gate G3-2 (minors-notes C6): the body-less access writes refused a JSON
body (G1-6) but still answered 200 to a form-encoded or multipart one and
dropped it, though the doc says a body with any key is a 400. ``api_view``
leaves ``request.json`` unset for form bodies, so the check never saw them.
They are refused now too, naming the keys, with nothing changed."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db

API = "/smallstack/api/access"
FORM = "application/x-www-form-urlencoded"


@pytest.fixture
def world(db):
    root = get_user_model().objects.create_superuser("c6-root", "c6@example.com", "pw-123456")
    target = get_user_model().objects.create_user("c6_tgt", "t@example.com", "pw-123456")
    group = Group.objects.create(name="c6-team")
    return Agent(root, access_level="auth").client, target, group


def _refused(resp, key):
    assert resp.status_code == 400, resp.content
    text = json.dumps(resp.json())
    assert key in text and "Nothing was changed" in text


def test_membership_put_refuses_a_form_body(world):
    client, target, group = world
    _refused(client.put(f"{API}/users/c6_tgt/groups/c6-team/", "expires=2027-01-01", content_type=FORM), "expires")
    assert not target.groups.filter(pk=group.pk).exists()


def test_membership_put_refuses_a_multipart_body(world):
    client, target, group = world
    body = encode_multipart(BOUNDARY, {"expires": "2027-01-01"})
    _refused(client.put(f"{API}/users/c6_tgt/groups/c6-team/", body, content_type=MULTIPART_CONTENT), "expires")
    assert not target.groups.filter(pk=group.pk).exists()


def test_membership_delete_refuses_a_form_body(world):
    client, target, group = world
    target.groups.add(group)
    _refused(client.delete(f"{API}/users/c6_tgt/groups/c6-team/", "reason=left", content_type=FORM), "reason")
    assert target.groups.filter(pk=group.pk).exists()


def test_group_permission_put_and_direct_delete_refuse_a_form_body(world):
    client, target, group = world
    url = f"{API}/groups/c6-team/permissions/accounts.view_user/"
    _refused(client.put(url, "until=2027-01-01", content_type=FORM), "until")
    assert not group.permissions.exists()
    perm = Permission.objects.get(content_type__app_label="accounts", codename="view_user")
    target.user_permissions.add(perm)
    url = f"{API}/users/c6_tgt/permissions/accounts.view_user/"
    _refused(client.delete(url, encode_multipart(BOUNDARY, {"note": "x"}), content_type=MULTIPART_CONTENT), "note")
    assert target.user_permissions.filter(pk=perm.pk).exists()


def test_an_empty_form_body_still_works(world):
    client, target, group = world
    assert client.put(f"{API}/users/c6_tgt/groups/c6-team/", "", content_type=FORM).status_code == 200
    assert target.groups.filter(pk=group.pk).exists()
