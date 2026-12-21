"""The agent's side of a lost-update test: a write over the real /mcp or REST
transport with an API token, as an agent makes it (not an ORM shortcut)."""

from __future__ import annotations

import json
from typing import Any

from django.test import Client

from apps.smallstack.models import APIToken


class Agent:
    def __init__(self, user: Any, access_level: str = "staff") -> None:
        _, raw = APIToken.create_token(user=user, name="agent", access_level=access_level)
        self.client = Client(HTTP_AUTHORIZATION=f"Bearer {raw}", SERVER_NAME="localhost")

    def tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call an MCP tool; the parsed result, which must not be a refusal."""
        resp = self.client.post(
            "/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
            ),
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        body = resp.json()
        assert "result" in body, body
        result = json.loads(body["result"]["content"][0]["text"])
        assert not body["result"]["isError"], result
        return result

    def tool_refusal(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call an MCP tool expected to refuse; the refusal's ``error``."""
        resp = self.client.post(
            "/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
            ),
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        body = resp.json()
        assert body["result"]["isError"], body
        return json.loads(body["result"]["content"][0]["text"])["error"]

    def rest(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        call = getattr(self.client, method.lower())
        if payload is None:
            return call(path)
        return call(path, data=json.dumps(payload), content_type="application/json")
