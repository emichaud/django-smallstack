"""API rate limits (apps/smallstack/rate_limits.py).

Each API token gets a budget a minute, reads and writes counted apart, staff
tokens a multiple of it. Over it, REST answers 429 with Retry-After and MCP
refuses with rate_limited, before anything runs. The numbers come from the
token's own limit, else the Limits page, else settings; browser sessions are
never limited.
"""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client

from apps.smallstack import rate_limits
from apps.smallstack.models import APIToken, RateLimitPolicy, RateLimitWindow

pytestmark = pytest.mark.django_db

User = get_user_model()
ME = "/api/auth/me/"
LIMITS = {"enabled": True, "read_per_minute": 3, "write_per_minute": 2, "staff_multiplier": 2}


@pytest.fixture(autouse=True)
def limits_on(settings):
    settings.SMALLSTACK_API_RATE_LIMITS = dict(LIMITS)
    rate_limits.invalidate()
    yield
    rate_limits.invalidate()


@pytest.fixture
def member():
    return User.objects.create_user("rl-member", password="pw-123456")


@pytest.fixture
def token(member):
    tok, raw = APIToken.create_token(user=member, name="loop", access_level="readonly")
    tok.raw = raw  # type: ignore[attr-defined]
    return tok


def _get(client, raw, path=ME):
    return client.get(path, HTTP_AUTHORIZATION=f"Bearer {raw}")


# -- which limit applies ------------------------------------------------------------


def test_the_limit_comes_from_the_token_then_the_page_then_settings(member, token):
    assert rate_limits.limit_for(token, write=False) == 3 and rate_limits.limit_for(token, write=True) == 2
    RateLimitPolicy.objects.create(read_per_minute=50, write_per_minute=5, staff_multiplier=3)
    rate_limits.invalidate()
    assert rate_limits.current().source == "page" and rate_limits.limit_for(token, write=False) == 50
    token.rate_limit = 7
    assert rate_limits.limit_for(token, write=False) == 7 == rate_limits.limit_for(token, write=True)
    token.rate_limit = 0
    assert rate_limits.limit_for(token, write=False) == 0  # its own: no limit


def test_staff_tokens_get_the_multiple(member, token):
    member.is_staff = True
    member.save()
    token.user.refresh_from_db()
    assert rate_limits.limit_for(token, write=False) == 6 and rate_limits.limit_for(token, write=True) == 4


def test_off_means_nothing_is_limited(settings, token):
    settings.SMALLSTACK_API_RATE_LIMITS = {**LIMITS, "enabled": False}
    rate_limits.invalidate()
    token.rate_limit = 1
    assert rate_limits.limit_for(token, write=False) == 0
    assert all(rate_limits.hit(token, write=False).allowed for _ in range(5))


def test_the_shipped_defaults():
    assert rate_limits.BUILT_IN == {
        "enabled": True,
        "read_per_minute": 120,
        "write_per_minute": 30,
        "staff_multiplier": 2,
    }


# -- counting -----------------------------------------------------------------------


def test_the_budget_is_a_minute_and_reads_and_writes_count_apart(token):
    t0 = 60 * 1_000_000 + 10.0
    assert [rate_limits.hit(token, write=False, now=t0).allowed for _ in range(4)] == [True, True, True, False]
    refused = rate_limits.hit(token, write=False, now=t0)
    assert refused.retry_after == 50 and refused.limit == 3 and "3 reads a minute" in refused.message
    assert rate_limits.hit(token, write=True, now=t0).allowed  # writes have their own
    assert rate_limits.hit(token, write=False, now=t0 + 60).allowed  # the next minute starts over
    row = RateLimitWindow.objects.get(key=f"token:{token.pk}:read", window=int(t0 // 60))
    assert row.count == 5 and row.rejected == 2


def test_old_minutes_are_pruned_as_new_ones_start(token):
    t0 = 60 * 1_000_000.0
    rate_limits.hit(token, write=False, now=t0)
    rate_limits.hit(token, write=False, now=t0 + 60 * (rate_limits.KEEP_MINUTES + 2))
    assert RateLimitWindow.objects.filter(key=f"token:{token.pk}:read").count() == 1


# -- REST ---------------------------------------------------------------------------


def test_rest_answers_429_with_retry_after_once_over(client, token):
    for _ in range(3):
        assert _get(client, token.raw).status_code == 200
    resp = _get(client, token.raw)
    assert resp.status_code == 429 and resp.json()["code"] == "rate_limited"
    assert 1 <= int(resp["Retry-After"]) <= 60
    assert resp["X-RateLimit-Limit"] == "3" and resp["X-RateLimit-Remaining"] == "0"


def test_every_answer_to_a_limited_token_carries_its_budget(client, token):
    """T3-11: the headers on a success too, so a client can pace itself before
    it's refused; none on a session's call."""
    resp = _get(client, token.raw)
    assert resp.status_code == 200
    assert resp["X-RateLimit-Limit"] == "3" and resp["X-RateLimit-Remaining"] == "2"
    assert int(resp["X-RateLimit-Reset"]) > 0
    assert _get(client, token.raw)["X-RateLimit-Remaining"] == "1"


def test_a_browser_session_is_never_limited(client, member):
    client.force_login(member)
    assert all(client.get(ME).status_code == 200 for _ in range(6))


def test_a_token_with_no_limit_of_its_own_runs_free(client, token):
    token.rate_limit = 0
    token.save(update_fields=["rate_limit"])
    assert all(_get(client, token.raw).status_code == 200 for _ in range(6))


# -- MCP ----------------------------------------------------------------------------


def test_mcp_refuses_with_rate_limited_before_the_tool_runs(token):
    from apps.mcp.server import clear_registry_for_tests, tool

    clear_registry_for_tests()
    calls: list = []

    @tool("rl_probe", "Counts calls.", {"type": "object", "properties": {}})
    def rl_probe(args):
        calls.append(1)
        return {"ok": True}

    try:

        def call():
            resp = Client().post(
                "/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "rl_probe"}}),
                content_type="application/json",
                HTTP_HOST="localhost",
                HTTP_AUTHORIZATION=f"Bearer {token.raw}",
            )
            return resp.json()["result"]

        results = [call() for _ in range(4)]
        assert [r["isError"] for r in results] == [False, False, False, True]
        refusal = json.loads(results[-1]["content"][0]["text"])
        assert refusal["error"]["code"] == "rate_limited" and len(calls) == 3
    finally:
        clear_registry_for_tests()


def test_mcp_resources_read_counts_as_a_read(token):
    """T3-11: resources/read was never counted, so a token over its limit kept reading."""

    def read():
        return Client().post(
            "/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "help://nope"}}
            ),
            content_type="application/json",
            HTTP_HOST="localhost",
            HTTP_AUTHORIZATION=f"Bearer {token.raw}",
        )

    answers = [read() for _ in range(4)]
    assert [a.status_code for a in answers] == [200, 200, 200, 429]
    assert answers[0]["X-RateLimit-Remaining"] == "2"
    assert "Rate limit reached" in answers[-1].json()["error"]["message"] and answers[-1]["Retry-After"]


def test_mcp_over_the_limit_is_one_shape_for_a_tool_and_a_resource(token):
    """G1-8: a tool call over the limit answered 200 with no Retry-After, a
    resource read 429 with one. Both now carry Retry-After and the same
    rate_limited object (a tool call's in its result, a read's as the error's
    data); only MCP's envelope differs."""
    from apps.mcp.server import clear_registry_for_tests, tool

    clear_registry_for_tests()

    @tool("rl_shape", "Reads.", {"type": "object", "properties": {}})
    def rl_shape(args):
        return {"ok": True}

    def rpc(method, params):
        return Client().post(
            "/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}),
            content_type="application/json",
            HTTP_HOST="localhost",
            HTTP_AUTHORIZATION=f"Bearer {token.raw}",
        )

    try:
        for _ in range(3):
            rpc("tools/call", {"name": "rl_shape"})
        by_tool = rpc("tools/call", {"name": "rl_shape"})
        by_read = rpc("resources/read", {"uri": "help://nope"})
    finally:
        clear_registry_for_tests()
    tool_refusal = json.loads(by_tool.json()["result"]["content"][0]["text"])["error"]
    read_refusal = by_read.json()["error"]["data"]
    assert by_tool.json()["result"]["isError"] is True and by_read.json()["error"]["code"] == -32029
    for response, refusal in ((by_tool, tool_refusal), (by_read, read_refusal)):
        assert int(response["Retry-After"]) == refusal["retry_after"] > 0
        assert refusal["code"] == "rate_limited" and refusal["message"]
    assert set(tool_refusal) == set(read_refusal)


# -- changing them --------------------------------------------------------------------


@pytest.fixture
def staff(client):
    user = User.objects.create_user("rl-staff", password="pw-123456", is_staff=True)
    client.force_login(user)
    return user


def test_the_limits_page_shows_them_and_who_is_busy(client, staff, token):
    for _ in range(5):
        rate_limits.hit(token, write=False)
    html = client.get("/smallstack/api/limits/").content.decode()
    assert "The defaults from settings" in html and "loop" in html
    assert "Changing them needs" in html  # staff without the permission read, not edit
    assert client.post("/smallstack/api/limits/", {"read_per_minute": 9}).status_code == 403


def test_the_limits_page_edits_and_resets(client, staff):
    staff.user_permissions.add(Permission.objects.get(codename="change_ratelimitpolicy"))
    form = {"enabled": "on", "read_per_minute": 200, "write_per_minute": 40, "staff_multiplier": 3}
    assert client.post("/smallstack/api/limits/", form).status_code == 302
    limits = rate_limits.current()
    assert (limits.source, limits.read_per_minute, limits.write_per_minute, limits.staff_multiplier) == (
        "page",
        200,
        40,
        3,
    )
    assert "Edited here" in client.get("/smallstack/api/limits/").content.decode()
    client.post("/smallstack/api/limits/", {"action": "reset"})
    assert not RateLimitPolicy.objects.exists() and rate_limits.current().read_per_minute == 3


def test_a_tokens_own_limit_is_set_on_its_page_by_whoever_may_change_limits(client, staff, token):
    url = f"/smallstack/tokens/{token.pk}/rate-limit/"
    assert client.post(url, {"rate_limit": "500"}).status_code == 403
    staff.user_permissions.add(
        Permission.objects.get(codename="change_ratelimitpolicy"),
        Permission.objects.get(codename="view_apitoken"),  # to open someone else's token page
    )
    client.post(url, {"rate_limit": "500"})
    token.refresh_from_db()
    assert token.rate_limit == 500
    page = client.get(f"/smallstack/tokens/{token.pk}/").content.decode()
    assert "500 a minute, reads and writes (its own)" in page and 'name="rate_limit"' in page
    client.post(url, {"rate_limit": ""})
    token.refresh_from_db()
    assert token.rate_limit is None


def test_its_owner_cant_raise_their_own(client, member, token):
    client.force_login(member)
    assert client.post(f"/smallstack/tokens/{token.pk}/rate-limit/", {"rate_limit": "0"}).status_code == 403


def test_sc_reads_and_changes_them(token):
    out = StringIO()
    call_command("sc", "token", "limit", stdout=out)
    assert "API rate limits on (the defaults from settings): 3 reads, 2 writes" in out.getvalue()
    call_command("sc", "token", "limit", "--read", "90", "--off", stdout=StringIO())
    assert rate_limits.current().read_per_minute == 90 and not rate_limits.current().enabled
    call_command("sc", "token", "limit", "--reset", stdout=StringIO())
    assert rate_limits.current().source == "settings"
    out = StringIO()
    call_command("sc", "token", "limit", token.prefix, "none", stdout=out)
    token.refresh_from_db()
    assert token.rate_limit == 0 and "No limit (its own)" in out.getvalue()


# -- seeing it ------------------------------------------------------------------------


def test_a_token_held_back_again_and_again_is_a_threat_signal(token):
    from apps.api.threats import detect_rate_limited_tokens

    for _ in range(15):
        rate_limits.hit(token, write=False)
    [signal] = detect_rate_limited_tokens(threshold=10)
    assert signal.count == 12 and "loop" in signal.label
