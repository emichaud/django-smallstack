"""One login token per user *and client* (evaluation 56, T5-9): a second
client's ``POST /api/auth/token/`` signed the first out, since both rotated the
user's single login token. A login that names its ``client`` gets its own."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture
def alice():
    return User.objects.create_user("t59-alice", password="pw-alice-1")


def _login(**extra):
    body = {"username": "t59-alice", "password": "pw-alice-1", **extra}
    return Client().post("/api/auth/token/", body, content_type="application/json")


def _me(raw: str) -> int:
    return Client().get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {raw}").status_code


def test_two_named_clients_keep_their_own_tokens(alice):
    web = _login(client="web").json()
    ios = _login(client="ios").json()
    assert web["client"] == "web" and ios["client"] == "ios"
    assert _me(web["token"]) == _me(ios["token"]) == 200  # the second login didn't sign the first out
    names = set(APIToken.objects.filter(user=alice, token_type="login", is_active=True).values_list("name", flat=True))
    assert names == {"Login token (web)", "Login token (ios)"}


def test_the_same_client_logging_in_again_rotates_only_its_own(alice):
    first = _login(client="web").json()["token"]
    other = _login(client="ios").json()["token"]
    again = _login(client="web").json()["token"]
    assert _me(first) == 401
    assert _me(again) == _me(other) == 200
    assert APIToken.objects.filter(user=alice, token_type="login", is_active=True).count() == 2


def test_without_a_client_it_is_the_one_default_token_as_before(alice):
    first = _login().json()
    second = _login().json()
    assert "client" not in first
    assert _me(first["token"]) == 401 and _me(second["token"]) == 200
    assert list(APIToken.objects.filter(user=alice, token_type="login").values_list("name", flat=True)) == [
        "Login token"
    ]
    # A named client beside it doesn't touch it.
    named = _login(client="cli").json()["token"]
    assert _me(second["token"]) == _me(named) == 200


@pytest.mark.parametrize(
    "value, why",
    [
        (7, "client must be a string"),
        ("a\nb", "client must not contain control characters"),
        # A NUL is refused at the boundary, before the view (evaluation 56, P1-3)
        ("a\x00", "JSON value 'client' contains a NUL character"),
        ("a\u2028b", "client must not contain control characters"),  # H1-7: the shared set
        ("a\u202eb", "client must not contain control characters"),
        # H3-3: invisible format characters (Cf) too
        ("a\u200bb", "client must not contain control characters"),
        ("a\ufeff", "client must not contain control characters"),
        ("a\U000e0041", "client must not contain control characters"),
        # H4-1: invisible but not Cf
        ("a\u3164", "client must not contain control characters"),
        ("a\u2800", "client must not contain control characters"),
        ("x" * 61, "client must be at most 60 characters"),
    ],
)
def test_a_bad_client_is_a_400_and_nothing_is_minted(alice, value, why):
    resp = _login(client=value)
    assert resp.status_code == 400
    assert why in str(resp.json())
    assert not APIToken.objects.filter(user=alice).exists()


def test_named_clients_past_the_cap_revoke_the_least_recently_used(alice, settings):
    settings.SMALLSTACK_LOGIN_TOKENS_PER_USER = 2
    default = _login().json()["token"]
    tokens = [_login(client=f"c{i}").json()["token"] for i in range(3)]
    assert _me(tokens[0]) == 401  # the oldest named one
    assert _me(tokens[1]) == _me(tokens[2]) == 200
    assert _me(default) == 200  # the default isn't counted
    active = APIToken.objects.filter(user=alice, token_type="login", is_active=True).exclude(name="Login token")
    assert active.count() == 2


def test_a_named_clients_token_refreshes_and_logs_out_alone(alice):
    web = _login(client="web").json()["token"]
    ios = _login(client="ios").json()["token"]
    refreshed = Client().post("/api/auth/token/refresh/", HTTP_AUTHORIZATION=f"Bearer {web}").json()["token"]
    assert _me(refreshed) == _me(ios) == 200
    Client().post("/api/auth/logout/", HTTP_AUTHORIZATION=f"Bearer {refreshed}")
    assert _me(refreshed) == 401 and _me(ios) == 200
