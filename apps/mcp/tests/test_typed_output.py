"""outputSchema derived from a handler's TypedDict return annotation."""

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, NotRequired, TypedDict

import pytest

from apps.mcp.server import (
    TOOL_HANDLERS,
    TOOL_REGISTRY,
    OutputSchemaMismatch,
    ToolError,
    clear_registry_for_tests,
    tool,
    tool_error,
)
from apps.mcp.typed_output import output_schema_from_annotation, schema_for_type


@pytest.fixture(autouse=True)
def _clean_registry():
    clear_registry_for_tests()
    yield
    clear_registry_for_tests()


class Owner(TypedDict):
    username: str
    email: str | None


class Invoice(TypedDict):
    """One invoice, as the tool returns it."""

    id: int
    status: Literal["draft", "sent", "paid"]
    total: Annotated[Decimal, "Amount due, as a decimal string."]
    issued: datetime.date
    owner: Owner
    lines: list[dict[str, Any]]
    tags: list[str]
    meta: Any
    paid_at: NotRequired[datetime.datetime | None]


def test_scalars_and_containers():
    assert schema_for_type(str) == {"type": "string"}
    assert schema_for_type(bool) == {"type": "boolean"}
    assert schema_for_type(int | None) == {"type": ["integer", "null"]}
    assert schema_for_type(list[int]) == {"type": "array", "items": {"type": "integer"}}
    assert schema_for_type(dict[str, int]) == {"type": "object", "additionalProperties": {"type": "integer"}}
    assert schema_for_type(dict[str, Any]) == {"type": "object"}
    assert schema_for_type(Any) == {}
    assert schema_for_type(Literal["a", "b"]) == {"enum": ["a", "b"], "type": "string"}


def test_typeddict_maps_keys_requiredness_and_descriptions():
    schema = schema_for_type(Invoice)
    assert schema["type"] == "object"
    assert schema["description"] == "One invoice, as the tool returns it."
    props = schema["properties"]
    assert props["status"] == {"enum": ["draft", "sent", "paid"], "type": "string"}
    assert props["total"] == {"type": "string", "description": "Amount due, as a decimal string."}
    assert props["issued"] == {"type": "string", "format": "date"}
    assert props["owner"]["properties"]["email"] == {"type": ["string", "null"]}
    assert props["meta"] == {}
    assert props["paid_at"] == {"anyOf": [{"type": "string", "format": "date-time"}, {"type": "null"}]}
    assert "paid_at" not in schema["required"]
    # Not Invoice.__required_keys__: under `from __future__ import annotations`
    # that lists paid_at too (Python can't see NotRequired in a string).
    assert set(schema["required"]) == {"id", "status", "total", "issued", "owner", "lines", "tags", "meta"}
    # Extra keys stay allowed: a TypedDict says what is there, not what isn't.
    assert "additionalProperties" not in schema


def test_annotation_derivation_rules():
    def typed(args: dict) -> Invoice: ...  # type: ignore[empty-body]

    def typed_or_error(args: dict) -> Invoice | ToolError: ...  # type: ignore[empty-body]

    def untyped(args: dict) -> dict[str, Any]: ...  # type: ignore[empty-body]

    def bare(args):  # noqa: ANN001, ANN202
        ...

    assert output_schema_from_annotation(typed) == schema_for_type(Invoice)
    # ToolError is the refusal path; it never reaches the schema.
    assert output_schema_from_annotation(typed_or_error) == schema_for_type(Invoice)
    assert output_schema_from_annotation(untyped) is None
    assert output_schema_from_annotation(bare) is None


class LocalRefusal(TypedDict):
    error: str


class MetricLike(TypedDict):
    """A success that reports a nullable error."""

    value: Any
    error: str | None


def test_any_typeddict_with_a_required_error_key_is_a_refusal():
    def handler(args: dict) -> Owner | LocalRefusal: ...  # type: ignore[empty-body]

    assert output_schema_from_annotation(handler) == schema_for_type(Owner)


def test_a_success_with_a_nullable_error_is_not_a_refusal():
    def handler(args: dict) -> MetricLike | ToolError: ...  # type: ignore[empty-body]

    assert output_schema_from_annotation(handler) == schema_for_type(MetricLike)


def test_tool_derives_its_schema_and_explicit_wins():
    @tool("typed_tool", "t")
    def typed_tool(args: dict) -> Owner | ToolError:
        return {"username": "a", "email": None}

    explicit = {"type": "object", "properties": {"x": {"type": "integer"}}}

    @tool("explicit_tool", "t", output_schema=explicit)
    def explicit_tool(args: dict) -> Owner:
        return {"username": "a", "email": None}

    assert TOOL_REGISTRY["typed_tool"].output_schema == schema_for_type(Owner)
    assert TOOL_REGISTRY["explicit_tool"].output_schema == explicit


def test_a_handler_that_breaks_its_annotation_fails_under_test_settings():
    @tool("liar", "t")
    def liar(args: dict) -> Owner | ToolError:
        if args.get("refuse"):
            return tool_error("not_found", "nope")
        return {"username": 5}  # type: ignore[typeddict-item]

    with pytest.raises(OutputSchemaMismatch, match="liar"):
        TOOL_HANDLERS["liar"]({})
    # A refusal is not held to the success schema.
    assert TOOL_HANDLERS["liar"]({"refuse": True})["error"]["code"] == "not_found"


def test_tool_error_shape():
    assert tool_error("conflict", "changed", fields={"a": ["x"]}) == {
        "error": {"code": "conflict", "message": "changed", "fields": {"a": ["x"]}}
    }
