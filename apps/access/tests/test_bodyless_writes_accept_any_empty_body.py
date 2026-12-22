"""Gate G4-6 (minors-notes C8): the body-less access writes refused an empty
form that wasn't zero-length, an empty multipart body (what ``new FormData()``
sends) or a bare ``&``, as "got a body", though the CHANGELOG says an empty
form works as before. A body that parses to no keys is empty, whatever its
encoding; one with a key is still refused."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db

URL = "/smallstack/api/access/users/c8_tgt/groups/c8-team/"
FORM = "application/x-www-form-urlencoded"
EMPTY_MULTIPART = f"--{BOUNDARY}--\r\n"


@pytest.fixture
def world(db):
    root = get_user_model().objects.create_superuser("c8-root", "c8@example.com", "pw-123456")
    target = get_user_model().objects.create_user("c8_tgt", "t@example.com", "pw-123456")
    group = Group.objects.create(name="c8-team")
    return Agent(root, access_level="auth").client, target, group


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        ("{}", "application/json"),
        ("null", "application/json"),
        ("", FORM),
        ("&", FORM),
        ("&&", FORM),
        (EMPTY_MULTIPART, MULTIPART_CONTENT),
        (encode_multipart(BOUNDARY, {}), MULTIPART_CONTENT),
    ],
    ids=["json-object", "json-null", "empty-form", "ampersand", "ampersands", "empty-multipart", "encoded-empty"],
)
def test_a_body_with_no_keys_is_empty(world, body, content_type):
    client, target, group = world
    resp = client.put(URL, body, content_type=content_type)
    assert resp.status_code == 200, resp.content
    assert target.groups.filter(pk=group.pk).exists()
    resp = client.delete(URL, body, content_type=content_type)
    assert resp.status_code == 200, resp.content
    assert not target.groups.filter(pk=group.pk).exists()


def test_a_multipart_body_with_a_key_is_still_refused(world):
    client, target, group = world
    resp = client.put(URL, encode_multipart(BOUNDARY, {"expires": "2027-01-01"}), content_type=MULTIPART_CONTENT)
    assert resp.status_code == 400, resp.content
    assert "expires" in resp.content.decode()
    assert not target.groups.filter(pk=group.pk).exists()


def test_a_form_with_an_empty_valued_key_is_still_refused(world):
    client, target, group = world
    resp = client.put(URL, "a=&b=", content_type=FORM)
    assert resp.status_code == 400, resp.content
    assert not target.groups.filter(pk=group.pk).exists()
