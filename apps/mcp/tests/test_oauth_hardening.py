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


# --- G2-2 (T1-7 rest): the challenge is checked by its RFC 7636 shape ------------

BAD_CHALLENGES = [
    " ",
    "abc",
    "é" * 43,
    CHALLENGE[:-1],
    CHALLENGE + "A",
    CHALLENGE[:-1] + "=",
    CHALLENGE[:-1] + "+",
    CHALLENGE + "\n",  # ``$`` matched before a trailing newline (G4-2)
]


@pytest.mark.parametrize("challenge", BAD_CHALLENGES)
def test_authorize_get_refuses_a_challenge_no_verifier_can_match(client, challenge):
    resp = _get(client, "https://claude.ai/cb", code_challenge=challenge)
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"


@pytest.mark.parametrize("challenge", BAD_CHALLENGES)
def test_consent_post_refuses_a_challenge_no_verifier_can_match_and_mints_nothing(client, challenge):
    resp = _post(client, code_challenge=challenge)
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"
    assert not APIToken.objects.filter(user=client.user).exists()
    assert not OAuthAuthorizationCode.objects.exists()


def test_plain_is_refused_on_get_and_post(client):
    plain = _get(client, "https://claude.ai/cb", code_challenge=VERIFIER, code_challenge_method="plain")
    assert plain.status_code == 400
    assert _post(client, code_challenge=CHALLENGE, code_challenge_method="plain").status_code == 400
    assert not APIToken.objects.filter(user=client.user).exists()


def test_a_well_formed_challenge_still_redeems(client):
    code = _code(_post(client))
    assert _token(client, code).status_code == 200


# --- G2-1 / G2-6: registration -----------------------------------------------------


def _register(body: object, raw: bytes | None = None):
    import json

    c = Client(SERVER_NAME="localhost")
    data = raw if raw is not None else json.dumps(body)
    return c.post("/mcp/oauth/register", data, content_type="application/json")


@pytest.mark.parametrize("bad", BAD_REDIRECTS + ["http://evil.com/cb", "javascript:alert(1)", "//evil/cb", ""])
def test_registration_refuses_a_redirect_uri_authorize_would_refuse(bad):
    resp = _register({"client_name": "x", "redirect_uris": ["https://claude.ai/cb", bad]})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize(
    "uri",
    [
        "https://claude.ai/api/mcp/auth_callback",
        "claude://claude.ai/mcp-auth-callback/abc",
        "http://127.0.0.1:33418/callback",
        "http://localhost:8765/cb",
        "http://[::1]:8765/callback",
    ],
)
def test_registration_accepts_what_authorize_accepts(uri):
    resp = _register({"client_name": "x", "redirect_uris": [uri]})
    assert resp.status_code == 201
    assert resp.json()["redirect_uris"] == [uri]


@pytest.mark.parametrize(
    "body, error",
    [
        ([1, 2], "invalid_client_metadata"),
        ("text", "invalid_client_metadata"),
        (5, "invalid_client_metadata"),
        (None, "invalid_client_metadata"),
        ({"client_name": 5}, "invalid_client_metadata"),
        ({"client_name": ["a"]}, "invalid_client_metadata"),
        ({"client_name": {"a": 1}}, "invalid_client_metadata"),
        ({"client_name": True}, "invalid_client_metadata"),
        ({"redirect_uris": "https://claude.ai/cb"}, "invalid_redirect_uri"),
        ({"redirect_uris": [5]}, "invalid_redirect_uri"),
        ({"redirect_uris": [None]}, "invalid_redirect_uri"),
        ({"redirect_uris": [["https://claude.ai/cb"]]}, "invalid_redirect_uri"),
        ({"redirect_uris": {"a": "https://claude.ai/cb"}}, "invalid_redirect_uri"),
    ],
)
def test_registration_answers_malformed_metadata_with_a_400(body, error):
    resp = _register(body)
    assert resp.status_code == 400
    assert resp.json()["error"] == error


@pytest.mark.parametrize(
    "raw",
    [b"[" * 100_000, b"\xff\xfe\x00", b"{", b'{"client_name": "\\ud800"}', b"NaN", b'{"redirect_uris": null}'],
)
def test_registration_never_500s_on_a_raw_body(raw):
    resp = _register(None, raw=raw)
    assert resp.status_code in (201, 400)


def test_registration_null_fields_and_a_huge_name():
    assert _register({"client_name": None, "redirect_uris": None}).json()["client_name"] == "anonymous"
    resp = _register({"client_name": "n" * 1_000_000, "redirect_uris": ["https://claude.ai/cb"]})
    assert resp.status_code == 201
    assert len(resp.json()["client_name"]) == 200


# --- G2-3: an IPv6 loopback redirect_uri can be reached after Allow --------------


def test_ipv6_loopback_is_not_put_in_the_csp(client):
    resp = _get(client, "http://[::1]:8765/callback")
    assert resp.status_code == 200
    form_action = next(d for d in resp["Content-Security-Policy"].split(";") if d.strip().startswith("form-action"))
    assert form_action.split() == ["form-action", "'self'"]  # CSP has no IPv6 source; never an invalid one
    assert resp.context["redirect_host"] == "[::1]:8765"


@pytest.mark.parametrize("decision, param", [("allow", "code="), ("deny", "error=access_denied")])
def test_ipv6_loopback_is_sent_on_without_a_form_action_redirect(client, decision, param):
    uri = "http://[::1]:8765/callback"
    resp = _post(client, uri, decision=decision)
    # A 302 after the form would be blocked by form-action 'self'; the page moves
    # on with a Refresh header (not a form navigation) and a link.
    assert resp.status_code == 200
    assert resp["Refresh"].startswith(f"0;url={uri}?") and param in resp["Refresh"]
    assert resp["Cache-Control"] == "no-store"
    url = resp["Refresh"].removeprefix("0;url=")
    assert url.replace("&", "&amp;").encode() in resp.content
    if decision == "allow":
        code = url.split("code=")[1].split("&")[0]
        assert _token(client, code, redirect_uri=uri).status_code == 200


def test_ipv4_loopback_and_localhost_still_302(client):
    for uri in ("http://127.0.0.1:8765/callback", "http://localhost:8765/callback"):
        resp = _post(client, uri)
        assert resp.status_code == 302 and resp["Location"].startswith(uri + "?code=")


# --- G3-1 / G3-8: each refusal names its real reason, the same everywhere ---------

REASONS = [
    ("https://claude.ai@evil.com/cb", "user@"),
    ("claude://claude.ai/mcp-auth-callback/abc#x", "#fragment"),
    ("https://claude.ai\\cb", "backslash"),
    ("https://claude.ai/c b", "spaces, control characters"),
    ("https://claude.ai/c\x01b", "spaces, control characters"),
    ("https://claudé.ai/cb", "non-ASCII"),
    ("https://claude.ai:99999/cb", "port"),
    ("https://a.com,evil.com/cb", "plain host[:port]"),
    ("http://evil.com/cb", "loopback host"),
    ("javascript:alert(1)", "loopback host"),
    ("http://[::1]:8765/cb\n", "spaces, control characters"),  # G4-2: no ``$``-before-newline pass
    ("claude://claude.ai/cb\n", "spaces, control characters"),
    ("http://[::1]@evil.com/cb", "plain host[:port]"),  # G4-3: was told its port was wrong
    ("https://[1.2.3.4]/cb", "plain host[:port]"),
]


@pytest.mark.parametrize("uri, reason", REASONS)
def test_each_redirect_refusal_says_why_at_authorize_post_and_registration(client, uri, reason):
    get = _get(client, uri)
    post = _post(client, uri)
    reg = _register({"redirect_uris": [uri]})
    assert get.status_code == post.status_code == reg.status_code == 400
    assert get.json()["error"] == post.json()["error"] == "invalid_request"
    assert reg.json()["error"] == "invalid_redirect_uri"
    said = {get.json()["error_description"], post.json()["error_description"], reg.json()["error_description"]}
    assert len(said) == 1, said  # one wording on every road
    assert reason in said.pop()
    if reason not in ("loopback host",):
        assert "loopback host" not in get.json()["error_description"]


# --- evaluation 56, G6-4: control characters in client_id / state / scope -------

CONTROL_VALUES = [
    "mcp_x\n2026-12-28 08:00:00,000 INFO forged",
    "mcp_x\x00",
    "mcp_x\r",
    "mcp_x\x7f",
    "mcp_x\x85",
    # H1-7: the Unicode line/paragraph separators and a bidi override, which the
    # log formatter escapes, were accepted (a token "MCP — a\u2028b" was minted).
    "mcp_x\u2028b",
    "mcp_x\u2029b",
    "mcp_x\u202egnp.exe",
    # H3-3: invisible format characters (Unicode Cf); "mcp_h3client\U000e0041"
    # was accepted and became the token's name.
    "mcp_h3client\U000e0041",
    "mcp_x\u200b",
    "mcp_x\u200d",
    "mcp_x\ufeff",
    "mcp_x\u00ad",
    "mcp_x\u2060",
    # H4-1: invisible but not Cf: the Hangul fillers, the Braille blank, the
    # combining grapheme joiner ("mcp_x\u3164" minted a token named like "mcp_x").
    "mcp_x\u3164",
    "mcp_x\u115f",
    "mcp_x\uffa0",
    "mcp_x\u2800",
    "mcp_x\u034f",
]


@pytest.mark.parametrize("field", ["client_id", "state", "scope"])
@pytest.mark.parametrize("value", CONTROL_VALUES)
def test_control_characters_are_refused_at_authorize_get_and_post(client, field, value):
    get = _get(client, "https://claude.ai/cb", **{field: value})
    allow = _post(client, **{field: value})
    deny = _post(client, decision="deny", **{field: value})
    for resp in (get, allow, deny):
        assert resp.status_code == 400
        assert resp.json() == {
            "error": "invalid_request",
            "error_description": f"{field} must not contain control characters",
        }
    # Read back: nothing was minted.
    assert not OAuthAuthorizationCode.objects.exists()
    assert not APIToken.objects.filter(user=client.user).exists()


@pytest.mark.parametrize("field", ["code", "code_verifier", "client_id", "redirect_uri"])
def test_control_characters_are_refused_at_token_and_the_code_stays_redeemable(client, field):
    code = _code(_post(client))
    resp = _token(client, code, **{field: "a\nb"})
    assert resp.status_code == 400
    assert resp.json()["error_description"] == f"{field} must not contain control characters"
    assert OAuthAuthorizationCode.objects.get(code=code).used_at is None
    assert _token(client, code).status_code == 200


def test_a_forged_client_id_cannot_write_a_second_line_in_the_text_log(client):
    """The round-1 repro, through the dev console's formatter."""
    import io
    import logging

    from apps.smallstack.logging import TextFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(TextFormatter(fmt="{levelname} {name} {message}", style="{"))
    oauth_logger = logging.getLogger("apps.mcp.oauth_views")
    oauth_logger.addHandler(handler)
    old_level = oauth_logger.level
    oauth_logger.setLevel(logging.INFO)
    forged = "INFO apps.mcp.oauth_views OAUTH AUTHORIZE allowed user_pk=1 client_id=FORGED"
    try:
        client.post(
            "/mcp/oauth/token",
            {"grant_type": "authorization_code", "code": "nope", "client_id": f"x\n{forged}"},
        )
        client.post("/mcp/oauth/authorize", {"client_id": f"x\n{forged}", "redirect_uri": "https://claude.ai/cb"})
    finally:
        oauth_logger.removeHandler(handler)
        oauth_logger.setLevel(old_level)
    lines = stream.getvalue().splitlines()
    assert lines, "the refusal is logged"
    assert not any(line.startswith(forged) for line in lines)
    assert "FORGED" not in stream.getvalue()


def test_oauth_refuses_exactly_what_the_log_formatter_escapes(client):
    """One definition (H1-7): every character the text formatter escapes is
    refused at the consent POST, and a plain non-ASCII value isn't."""
    from apps.smallstack.logging import CONTROL_CHARS_RE, escape_control_chars

    samples = ["\x01", "\x1b", "\x9f", "\u061c", "\u200e", "\u200f", "\u2028", "\u2029", "\u202a", "\u2066", "\u2069"]
    for ch in samples:
        assert CONTROL_CHARS_RE.fullmatch(ch) and escape_control_chars(ch) != ch
        assert _post(client, state=f"s{ch}").status_code == 400, repr(ch)
    assert not OAuthAuthorizationCode.objects.exists()
    assert _post(client, state="ünï-状态").status_code == 302  # letters aren't controls


def test_an_invisible_client_id_mints_no_token_and_redeems_nothing(client):
    """H3-3, the repro: the consent POST with a tag character in client_id."""
    resp = _post(client, client_id="mcp_h3client\U000e0041")
    assert resp.status_code == 400
    assert not APIToken.objects.filter(user=client.user).exists()
    # A plain client_id still mints, under its own name (read back).
    assert _post(client, client_id="mcp_h3client").status_code == 302
    assert list(APIToken.objects.filter(user=client.user).values_list("name", flat=True)) == ["MCP — mcp_h3client"]


@pytest.mark.parametrize("name", ["a\nb", "a\x00", "a\x1b[31m", "a\u2028b", "a\u202eb"])
def test_registration_refuses_control_characters_in_client_name(name):
    resp = _register({"client_name": name, "redirect_uris": ["https://claude.ai/cb"]})
    assert resp.status_code == 400
    assert resp.json() == {
        "error": "invalid_client_metadata",
        "error_description": "client_name must not contain control characters",
    }


def test_registration_keeps_a_plain_non_ascii_client_name():
    resp = _register({"client_name": "Zoë's 客户端 👩\u200d💻", "redirect_uris": ["https://claude.ai/cb"]})
    assert resp.status_code == 201
    assert resp.json()["client_name"] == "Zoë's 客户端 👩\u200d💻"


# -- P1-15: response_type -------------------------------------------------------


@pytest.mark.parametrize("response_type", ["token", "code\x00", "code token", "CODE", "", "id_token"])
def test_a_response_type_other_than_code_is_refused(client, response_type):
    resp = _get(client, "https://claude.ai/cb", response_type=response_type)
    assert resp.status_code == 400
    assert resp.json()["error"] == "unsupported_response_type"
    assert "csrfmiddlewaretoken" not in resp.content.decode()  # no consent page to allow
    assert not OAuthAuthorizationCode.objects.exists()


def test_claudes_request_still_reaches_the_consent_page(client):
    """What Claude.ai / Claude Desktop send: response_type=code, S256 PKCE, state."""
    resp = _get(client, "https://claude.ai/api/mcp/auth_callback", response_type="code", scope="read")
    assert resp.status_code == 200
    assert 'name="decision"' in resp.content.decode()
    # Without the parameter (as before this check) it is served too.
    assert _get(client, "https://claude.ai/cb").status_code == 200


# --- evaluation 56, P1-6: over-long values refused before anything is minted ---


@pytest.mark.parametrize(
    ("field", "value", "limit"),
    [
        ("client_id", "c" * 65, 64),
        ("client_id", "c" * 300, 64),
        ("scope", "read " * 41, 200),
        ("redirect_uri", "https://claude.ai/" + "p" * 190, 200),
    ],
)
def test_an_over_long_value_is_refused_at_get_and_post_and_nothing_is_minted(client, field, value, limit):
    """Postgres refused the over-long client_id (varchar 64) or scope (200) at
    the code's INSERT, after the token had been created: a 500 and a live OAuth
    token with no code to redeem it. SQLite stored it, so this passed there."""
    if field == "redirect_uri":
        get, allow = _get(client, value), _post(client, redirect_uri=value)
    else:
        get, allow = _get(client, "https://claude.ai/cb", **{field: value}), _post(client, **{field: value})
    for resp in (get, allow):
        assert resp.status_code == 400
        assert resp.json() == {
            "error": "invalid_request",
            "error_description": f"{field} must be at most {limit} characters",
        }
    assert not OAuthAuthorizationCode.objects.exists()
    assert not APIToken.objects.filter(user=client.user).exists()


def test_the_longest_client_id_is_minted_and_redeemed(client):
    code = _code(_post(client, client_id="c" * 64))
    token = APIToken.objects.get(user=client.user)
    assert token.name.endswith("c" * 64)
    assert _token(client, code, client_id="c" * 64).status_code == 200


def test_a_token_is_never_left_without_its_code(client, monkeypatch):
    """The mint is atomic: when the code can't be stored, the token isn't either."""
    from apps.mcp import oauth_views

    def refuse(**kwargs):
        raise RuntimeError("the code row could not be stored")

    monkeypatch.setattr(oauth_views.OAuthAuthorizationCode.objects, "create", refuse)
    client.raise_request_exception = False
    assert _post(client).status_code == 500
    assert not APIToken.objects.filter(user=client.user).exists()


def test_revoke_answers_200_to_a_token_with_a_nul(client):
    """RFC 7009: an unknown token is a 200, a token that can't be one too (it
    never reaches the lookup, which Postgres would refuse)."""
    resp = Client(SERVER_NAME="localhost").post("/mcp/oauth/revoke", {"token": "ssk_a\x00b"})
    assert resp.status_code == 200
