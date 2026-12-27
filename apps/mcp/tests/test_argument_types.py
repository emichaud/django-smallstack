"""Every tool refuses a wrong-typed argument in the refusal vocabulary.

A tool handed a number where it reads a string (``search_users {query: 987654}``
→ ``query.strip()``), a word where it looks up an id (``decide_approval {id:
"x"}``) or a non-object ``arguments`` raised, and the caller got a JSON-RPC
-32603 naming the exception (main-review G1-3: 22 of 660 calls). The dispatcher
now checks each argument against the tool's ``inputSchema`` type and refuses
with ``invalid_argument`` before the tool runs; a junk value of the right type
that a tool can't use (a post id that isn't a UUID) is a refusal too.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.mcp.server import REFUSAL_CODES, TOOL_REGISTRY
from apps.mcp.views import argument_type_problems

pytestmark = pytest.mark.django_db


def _test_probe_tools() -> set[str]:
    """``query_dataset_*`` tools that other test modules registered for their own probes.

    Collection imports every test module first, so a probe dataset (a ``managed = False``
    model with no table) is in the registry here; it isn't a tool the project ships.
    """
    from apps.datasets.registry import all_defs

    return {f"query_dataset_{d.key}" for d in all_defs(dynamic=False) if ".tests." in getattr(d.fn, "__module__", "")}


_TOOLS = sorted(set(TOOL_REGISTRY) - _test_probe_tools())

#: Values of each JSON type, tried in order for one the declared type doesn't take.
_CANDIDATES = (("string", "c3-x"), ("integer", 987654), ("array", ["c3"]), ("object", {"c3": 1}))


@pytest.fixture
def superuser_bearer(db):
    from apps.smallstack.models import APIToken

    admin = get_user_model().objects.create_superuser("c3_mcp_admin", "c3@x.test", "x")
    _, raw = APIToken.create_token(user=admin, name="c3", access_level="staff")
    return f"Bearer {raw}"


def _call(bearer: str, name: str, arguments) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    resp = Client().post(
        "/mcp", data=json.dumps(body), content_type="application/json", HTTP_HOST="localhost", HTTP_AUTHORIZATION=bearer
    )
    return resp.json()


def _refusal_code(answer: dict) -> str | None:
    assert "error" not in answer, answer["error"]  # never a JSON-RPC error (-32603 naming the exception)
    result = answer["result"]
    if not result.get("isError"):
        return None
    return json.loads(result["content"][0]["text"])["error"]["code"]


def _wrong_value(prop: dict):
    """A value of a type *prop* doesn't declare ("c3-x" is no number, so it is
    wrong for an integer too), or None when it takes them all."""
    declared = prop["type"]
    kinds = set(declared if isinstance(declared, list) else [declared])
    takes = {"string": {"string"}, "integer": {"integer", "number"}, "array": {"array"}, "object": {"object"}}
    for kind, value in _CANDIDATES:
        if not kinds & takes[kind]:
            return value
    return None


def test_the_check_covers_the_shipped_tools() -> None:
    assert len(_TOOLS) > 100


@pytest.mark.parametrize("name", _TOOLS)
def test_a_wrong_typed_argument_is_refused_before_the_tool_runs(superuser_bearer, name) -> None:
    properties = (TOOL_REGISTRY[name].input_schema or {}).get("properties") or {}
    for arg, prop in properties.items():
        wrong = _wrong_value(prop) if isinstance(prop, dict) and prop.get("type") else None
        if wrong is None:
            continue
        answer = _call(superuser_bearer, name, {arg: wrong})
        assert _refusal_code(answer) == "invalid_argument", (arg, wrong, answer)
        assert arg in json.loads(answer["result"]["content"][0]["text"])["error"]["message"]
    for arguments in ("x", 5, ["a"]):
        assert _refusal_code(_call(superuser_bearer, name, arguments)) == "invalid_argument"


@pytest.mark.parametrize("name", _TOOLS)
def test_junk_of_the_right_type_is_a_refusal_not_an_internal_error(superuser_bearer, name) -> None:
    """G1's junk-required case: every required argument given a value of its
    type that names nothing (an id, a slug, a UUID that doesn't exist)."""
    schema = TOOL_REGISTRY[name].input_schema or {}
    properties = schema.get("properties") or {}
    required = schema.get("required") or next((alt.get("required", []) for alt in schema.get("anyOf", [])), [])
    junk = {"integer": 987654, "number": 987654, "boolean": True, "array": ["c3-nope"], "object": {"c3": "nope"}}
    arguments = {}
    for arg in required:
        prop = properties.get(arg) or {}
        kind = prop.get("type")
        kind = kind[0] if isinstance(kind, list) else kind
        arguments[arg] = prop["enum"][0] if "enum" in prop else junk.get(kind, "c3-nope")
    code = _refusal_code(_call(superuser_bearer, name, arguments))
    assert code is None or code in REFUSAL_CODES


def test_a_numeric_string_is_still_an_integer() -> None:
    """Models often send an id as "42"; the tools convert it, so it isn't refused."""
    schema = {"properties": {"id": {"type": "integer"}, "q": {"type": ["string", "null"]}}}
    assert argument_type_problems(schema, {"id": "42", "q": None}) == []
    assert argument_type_problems(schema, {"id": True}) == ["id: expected integer, got boolean"]


# --- What a tool takes beyond its native types, through /mcp (G3-6) -----------
#
# The type check holds a caller to the schema, so a string form a handler reads
# (and the docs promise) has to be in the schema, or the dispatcher refuses a
# call that worked before it. Each case runs the real dispatcher and reads the
# result back.


def test_dashboard_update_card_reads_options_sent_as_a_json_string(superuser_bearer) -> None:
    """dashboards.md: options sent as a JSON string are read as that object."""
    from apps.dashboards.models import Dashboard

    assert _refusal_code(_call(superuser_bearer, "create_dashboard", {"name": "c3 opts", "slug": "c3-opts"})) is None
    card = {"dashboard": "c3-opts", "type": "ranked", "dataset": "smallstack_api_tokens", "agg": "count", "id": "c3r"}
    added = _call(superuser_bearer, "dashboard_add_card", {**card, "options": {"dimension": "access_level"}})
    assert _refusal_code(added) is None
    changes = {"dashboard": "c3-opts", "cell_id": "c3r", "options": '{"limit": 3}'}
    changed = _call(superuser_bearer, "dashboard_update_card", changes)
    assert _refusal_code(changed) is None
    [cell] = Dashboard.objects.get(slug="c3-opts").layout
    assert cell["options"] == {"dimension": "access_level", "limit": 3}


def test_calendar_events_takes_a_comma_separated_string(superuser_bearer) -> None:
    answer = _call(superuser_bearer, "calendar_events", {"calendars": "smallstack_api_tokens"})
    assert _refusal_code(answer) is None
    assert json.loads(answer["result"]["content"][0]["text"])["calendars"] == ["smallstack_api_tokens"]


def test_a_saved_calendar_view_takes_its_calendars_as_one_string(superuser_bearer) -> None:
    from apps.calendar.models import SavedCalendarView

    answer = _call(superuser_bearer, "create_calendar_view", {"name": "c3 view", "datasets": "smallstack_api_tokens"})
    assert _refusal_code(answer) is None
    assert SavedCalendarView.objects.get(name="c3 view").datasets == ["smallstack_api_tokens"]


def test_a_generated_list_field_declares_the_string_its_form_field_reads() -> None:
    """The factory types a list field ["array", "string"] when its form field
    reads one string as the list (CalendarKeysField), and "array" when it
    refuses one (a plain MultipleChoiceField), so the dispatcher's check lets
    through exactly what the form takes."""
    from django import forms

    from apps.calendar.forms import CalendarKeysField
    from apps.mcp.factory import _takes_a_string

    assert _takes_a_string(CalendarKeysField(choices=[("a", "A")]))
    assert not _takes_a_string(forms.MultipleChoiceField(choices=[("a", "A")]))
    for name in ("create_calendar_view", "update_calendar_view"):
        assert TOOL_REGISTRY[name].input_schema["properties"]["datasets"]["type"] == ["array", "string"]
    assert TOOL_REGISTRY["create_report"].input_schema["properties"]["periods"]["type"] == "array"
