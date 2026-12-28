"""Transport hardening from the v0.42.0 review (evaluation 56, T1-1, T1-8):
the Bearer scheme, WWW-Authenticate's error code, and GET /mcp's Accept test."""

from __future__ import annotations

import json

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db


# --- T1-8: Bearer scheme and WWW-Authenticate ---------------------------------------


def _rpc(method="initialize", **extra):
    return Client(SERVER_NAME="localhost").post(
        "/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}),
        content_type="application/json",
        **extra,
    )


@pytest.mark.parametrize("scheme", ["bearer", "BEARER", "BeArEr"])
def test_bearer_scheme_is_case_insensitive(readonly_token, scheme):
    _, raw = readonly_token
    resp = _rpc("tools/list", HTTP_AUTHORIZATION=f"{scheme} {raw}")
    assert resp.status_code == 200


def test_no_credentials_gets_no_error_code_in_www_authenticate():
    resp = _rpc("initialize")
    assert resp.status_code == 401
    header = resp["WWW-Authenticate"]
    assert header.startswith("Bearer ")
    assert "resource_metadata=" in header
    assert "error=" not in header


def test_a_bad_token_gets_invalid_token():
    resp = _rpc("tools/list", HTTP_AUTHORIZATION="Bearer not-a-real-key")
    assert resp.status_code == 401
    assert 'error="invalid_token"' in resp["WWW-Authenticate"]


# --- T1-1: GET /mcp Accept negotiation ----------------------------------------------


@pytest.mark.parametrize(
    "accept, status",
    [
        ("text/event-stream", 405),
        ("TEXT/EVENT-STREAM", 405),
        ("Text/Event-Stream; charset=utf-8", 405),
        ("application/json, text/event-stream", 405),
        ("application/json, text/event-stream;q=0.5", 405),
        ("text/event-stream;q=0", 200),
        ("text/event-stream; q=0.000", 200),
        ("text/event-streamx", 200),
        ("x-text/event-stream", 200),
        ("*/*", 200),
        ("text/*", 200),
        ("application/json", 200),
        ("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", 200),
        ("", 200),
    ],
)
def test_get_event_stream_negotiation(accept, status):
    resp = Client(SERVER_NAME="localhost").get("/mcp", HTTP_ACCEPT=accept)
    assert resp.status_code == status
