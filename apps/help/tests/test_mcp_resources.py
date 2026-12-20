"""The help pages as MCP resources, over the real /mcp endpoint."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings

from apps.help.mcp_tools import URI_PREFIX, page_uri, register_help_resources
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _registered():
    # The MCP suite's clear_registry_for_tests() wipes providers; put ours back.
    register_help_resources()


def _rpc(method: str, params: dict[str, Any] | None = None, *, auth: bool = True) -> Any:
    extra: dict[str, Any] = {}
    if auth:
        user, _ = get_user_model().objects.get_or_create(username="reader")
        _, raw = APIToken.create_token(user=user, name="t", access_level="auth")
        extra["HTTP_AUTHORIZATION"] = f"Bearer {raw}"
    return Client().post(
        "/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
        content_type="application/json",
        HTTP_HOST="localhost",
        **extra,
    )


def _help_resources() -> list[dict[str, Any]]:
    resources = _rpc("resources/list").json()["result"]["resources"]
    return [r for r in resources if r["uri"].startswith(URI_PREFIX)]


def test_every_help_page_is_listed_as_markdown():
    from apps.help.utils import get_all_pages

    listed = _help_resources()
    assert len(listed) == len(get_all_pages()) > 0
    assert all(r["mimeType"] == "text/markdown" and r["name"] for r in listed)


def test_anonymous_listing_is_empty_not_an_error():
    assert _rpc("resources/list", auth=False).json()["result"] == {"resources": []}


def test_reading_a_listed_page_returns_its_markdown():
    from apps.help.utils import get_help_page_markdown

    uri = page_uri("smallstack", "mcp")
    assert any(r["uri"] == uri for r in _help_resources())
    content = _rpc("resources/read", {"uri": uri}).json()["result"]["contents"][0]
    assert content["mimeType"] == "text/markdown"
    assert content["text"] == get_help_page_markdown("mcp", "smallstack")["markdown"]


@pytest.mark.parametrize(
    "uri",
    [
        f"{URI_PREFIX}smallstack/no-such-page",
        f"{URI_PREFIX}../../pyproject",
        f"{URI_PREFIX}smallstack/../../../pyproject",
        "smallstack://elsewhere/mcp",
    ],
)
def test_unlisted_uris_are_not_found(uri):
    assert _rpc("resources/read", {"uri": uri}).json()["error"]["code"] == -32002


@override_settings(SMALLSTACK_DOCS_ENABLED=False)
def test_turning_off_the_smallstack_docs_hides_them_here_too():
    assert not any(r["uri"].startswith(f"{URI_PREFIX}smallstack/") for r in _help_resources())
    assert _rpc("resources/read", {"uri": page_uri("smallstack", "mcp")}).json()["error"]["code"] == -32002


def test_resources_read_requires_auth():
    assert _rpc("resources/read", {"uri": page_uri("smallstack", "mcp")}, auth=False).status_code == 401
