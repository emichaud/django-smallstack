"""One Authorization parser for every surface; the scheme in any case (RFC 7235
§2.1). Evaluation 56, G2-5: MCP took ``bearer <tok>``, REST answered 401 and fell
through to the session."""

from __future__ import annotations

import base64

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.authorization import parse_authorization
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.mark.parametrize(
    "header, parsed",
    [
        ("Bearer abc", ("bearer", "abc")),
        ("bearer abc", ("bearer", "abc")),
        ("BeArEr   abc  ", ("bearer", "abc")),
        ("  Basic dXNlcjp0b2s=", ("basic", "dXNlcjp0b2s=")),
        ("Bearer", ("bearer", "")),
        ("", ("", "")),
        ("Bearerx abc", ("bearerx", "abc")),
    ],
)
def test_parse_authorization(header, parsed):
    assert parse_authorization(header) == parsed


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER", "bEaReR"])
@pytest.mark.parametrize("path", ["/api/auth/me/", "/smallstack/api/blog/posts/"])
def test_rest_takes_the_bearer_scheme_in_any_case(scheme, path):
    owner = User.objects.create_user("c4_tok", password="x", is_staff=True)
    _, raw = APIToken.create_token(user=owner, name="c4", access_level="auth")
    resp = Client(SERVER_NAME="localhost").get(path, HTTP_AUTHORIZATION=f"{scheme} {raw}")
    assert resp.status_code == 200, (scheme, path, resp.content[:200])


def test_a_lower_case_bearer_is_the_token_not_the_session():
    owner = User.objects.create_user("c4_tok", password="x", is_staff=True)
    other = User.objects.create_user("c4_session", password="x")
    _, raw = APIToken.create_token(user=owner, name="c4", access_level="auth")
    web = Client(SERVER_NAME="localhost")
    web.force_login(other)
    assert web.get("/api/auth/me/", HTTP_AUTHORIZATION=f"bearer {raw}").json()["username"] == "c4_tok"
    # A bad token in any case is a 401, never the session's answer.
    assert web.get("/api/auth/me/", HTTP_AUTHORIZATION="bearer nope").status_code == 401


def test_basic_in_any_case_carries_a_token():
    owner = User.objects.create_user("c4_tok", password="x", is_staff=True)
    _, raw = APIToken.create_token(user=owner, name="c4", access_level="auth")
    value = base64.b64encode(f"x:{raw}".encode()).decode()
    resp = Client(SERVER_NAME="localhost").get("/api/auth/me/", HTTP_AUTHORIZATION=f"basic {value}")
    assert resp.status_code == 200
