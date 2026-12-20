"""Call every generated list tool and every search tool once, so their
outputSchemas are proven by the suite, not just declared.

Under MCP_VALIDATE_OUTPUT_SCHEMAS (test settings) each call checks its result
against the tool's outputSchema; a client that validates rejects a mismatching
result outright. The typed parts of these schemas are the envelopes (list's
count/total/limit/results, search's results array), which one call per tool
proves. ``pytest --mcp-schema-coverage`` lists the schema'd tools still unproven.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth import get_user_model

from apps.mcp.server import TOOL_HANDLERS, TOOL_REGISTRY, ToolContext, reset_context, set_context

pytestmark = pytest.mark.django_db


def _schemad(prefix: str) -> list[str]:
    return sorted(n for n, t in TOOL_REGISTRY.items() if n.startswith(prefix) and t.output_schema)


def _call(name: str, args: dict[str, Any]) -> Any:
    user, _ = get_user_model().objects.get_or_create(
        username="schema-smoke", defaults={"is_staff": True, "is_superuser": True}
    )
    token = set_context(ToolContext(user=user, token=None))
    try:
        return TOOL_HANDLERS[name](args)
    finally:
        reset_context(token)


@pytest.mark.parametrize("name", _schemad("list_"))
def test_list_tool_matches_its_schema(name: str) -> None:
    result = _call(name, {"limit": 5})
    assert isinstance(result, dict)
    assert not result.get("error"), result


@pytest.mark.parametrize("name", _schemad("search_"))
def test_search_tool_matches_its_schema(name: str) -> None:
    result = _call(name, {"query": "test"})
    assert isinstance(result, dict)
    assert "results" in result
