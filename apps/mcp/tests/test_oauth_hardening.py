"""OAuth hardening from the v0.42.0 review (evaluation 56, T1-2..T1-7, T1-9).

Each test names the finding it guards. The redirect_uri tests check the exact
string the server would redirect to, the CSP built from it, and that nothing
is minted when it is refused.
"""

from __future__ import annotations

import base64
import hashlib

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.mcp.models import OAuthAuthorizationCode
from apps.smallstack.models import APIToken

User = get_user_model()
pytestmark = pytest.mark.django_db

VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture
def client():
    user = User.objects.create_user(username="c2_oauth", password="p")
    c = Client(SERVER_NAME="localhost")
    c.force_login(user)
    c.user = user
    return c


def _get(client, redirect_uri, **extra):
    params = {
        "client_id": "mcp_x",
        "redirect_uri": redirect_uri,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "s1",
        **extra,
    }
    return client.get("/mcp/oauth/authorize", params)


def _post(client, redirect_uri="https://claude.ai/cb", decision="allow", **extra):
    data = {
        "client_id": "mcp_x",
        "redirect_uri": redirect_uri,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "s1",
        "scope": "read",
        "decision": decision,
        **extra,
    }
    return client.post("/mcp/oauth/authorize", data)


def _code(resp) -> str:
    return resp["Location"].split("code=")[1].split("&")[0]


# --- T1-2 / T1-3 / T1-4 / T1-9: redirect_uri -----------------------------------

BAD_REDIRECTS = [
    # T1-2: whitespace / ';' / ',' in the authority would land in the CSP
    "https://a.com *",
    "https://a.com;script-src *",
    "https://a.com; script-src *",
    "https://a.com,evil.com/cb",
    "claude://a.com *;report-uri https://evil",
    # T1-3: control characters and whitespace urlparse would strip, then redirect raw
    "\x00claude://claude.ai/cb",
    " claude://claude.ai/cb",
    "\thttp://localhost/cb",
    "https://claude.ai/cb\r\nX: 1",
    "https://claude.ai/c b",
    # T1-4: RFC 6749 §3.1.2 — no fragment
    "claude://claude.ai/cb?x=1#frag",
    "http://localhost/cb#frag",
    "https://claude.ai/cb#",
    # T1-9: userinfo makes the shown destination lie
    "https://claude.ai@evil.com/cb",
    "https://user:pw@claude.ai/cb",
    "claude://claude.ai@evil.com/cb",
    # a backslash reads as '/' in a browser's https URL
    "https://claude.ai\\@evil.com/cb",
]


@pytest.mark.parametrize("bad", BAD_REDIRECTS)
def test_authorize_get_refuses_malformed_redirect_uri(client, bad):
    resp = _get(client, bad)
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"


@pytest.mark.parametrize("bad", BAD_REDIRECTS)
def test_authorize_post_refuses_malformed_redirect_uri_and_mints_nothing(client, bad):
    for decision in ("allow", "deny"):
        resp = _post(client, bad, decision=decision)
        assert resp.status_code == 400, (bad, decision)
    assert not APIToken.objects.filter(user=client.user).exists()
    assert not OAuthAuthorizationCode.objects.exists()


@pytest.mark.parametrize(
    "uri, csp_source, shown",
    [
        ("https://claude.ai/api/mcp/auth_callback", "https://claude.ai", "claude.ai"),
        ("https://Claude.AI:8443/cb?x=1", "https://claude.ai:8443", "claude.ai:8443"),
        ("http://127.0.0.1:33418/callback", "http://127.0.0.1:33418", "127.0.0.1:33418"),
        ("claude://claude.ai/mcp-auth-callback/abc", "claude://claude.ai", "claude://claude.ai"),
    ],
)
def test_csp_and_destination_come_from_the_validated_host(client, uri, csp_source, shown):
    resp = _get(client, uri)
    assert resp.status_code == 200
    csp = resp["Content-Security-Policy"]
    form_action = next(d for d in csp.split(";") if d.strip().startswith("form-action"))
    assert form_action.split() == ["form-action", "'self'", csp_source]
    assert resp.context["redirect_host"] == shown


def test_the_redirect_goes_to_the_exact_validated_string(client):
    uri = "claude://claude.ai/mcp-auth-callback/abc?x=1"
    resp = _post(client, uri)
    assert resp.status_code == 302
    assert resp["Location"].startswith(uri + "&code=")


# --- T1-5 / T1-6: /token --------------------------------------------------------


def _token(client, issued_code, **extra):
    data = {"grant_type": "authorization_code", "code": issued_code, "code_verifier": VERIFIER, "client_id": "mcp_x"}
    data.update(extra)
    return client.post("/mcp/oauth/token", data)


def test_token_non_ascii_verifier_is_invalid_grant_not_500(client):
    code = _code(_post(client))
    resp = _token(client, code, code_verifier="é" * 50)
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("field", ["code", "code_verifier", "client_id", "redirect_uri"])
def test_token_nul_in_any_field_is_400_not_500(client, field):
    code = _code(_post(client))
    resp = _token(client, code, **{field: "a\x00b"})
    assert resp.status_code == 400
    assert resp.json()["error"] in ("invalid_request", "invalid_grant")


def test_token_refuses_a_code_issued_to_another_client(client):
    code = _code(_post(client))
    resp = _token(client, code, client_id="mcp_someoneelse")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_grant"
    # Refused before the claim: the rightful client can still redeem it.
    assert OAuthAuthorizationCode.objects.get(code=code).used_at is None
    assert _token(client, code).status_code == 200


def test_token_requires_client_id(client):
    code = _code(_post(client))
    resp = _token(client, code, client_id="")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"
    assert OAuthAuthorizationCode.objects.get(code=code).used_at is None


# --- T1-7: consent POST re-checks the required params ----------------------------


@pytest.mark.parametrize("missing", ["code_challenge", "client_id"])
def test_consent_post_without_required_params_mints_nothing(client, missing):
    resp = _post(client, **{missing: ""})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"
    assert not APIToken.objects.filter(user=client.user).exists()
    assert not OAuthAuthorizationCode.objects.exists()
