"""outputSchema from a tool handler's return annotation.

Annotate a handler ``-> MyResult`` (a ``TypedDict``) or ``-> MyResult | ToolError``
and ``@tool`` derives the tool's outputSchema from it, so the schema a client
validates against and the shape mypy checks the handler body against are one
declaration and cannot drift apart. An explicit ``output_schema=`` still wins;
a handler annotated ``dict[str, Any]`` (or not at all) declares no schema.

The mapping (to what the dispatcher actually puts on the wire):

- ``str`` / ``int`` / ``float`` / ``bool`` / ``None`` → string / integer / number / boolean / null
- ``datetime`` / ``date`` / ``time`` / ``Decimal`` / ``UUID`` → string (the
  dispatcher encodes them with ``str``)
- ``Any`` / ``object`` → no constraint
- ``list[T]`` / ``tuple[T, ...]`` → array of T; ``dict[str, T]`` → object of T
- ``Literal["a", "b"]`` → enum; ``X | Y`` → anyOf (``T | None`` → nullable T)
- a ``TypedDict`` → object: its keys, ``required`` from its required keys
  (``NotRequired[...]`` / ``total=False`` respected); extra keys stay allowed
- ``Annotated[T, "text"]`` → T with ``description: "text"``

A type outside this list maps to ``{}`` (no constraint) with a warning, never
an exception: most apps register their tools inside ``try/except``, where a
raise would quietly drop the tool. Refusal members of a union (``ToolError``,
or any TypedDict with a required ``error`` key) are left out: a refusal is sent
as text only and never meets the schema.
"""

from __future__ import annotations

import datetime
import logging
import types
import typing
from decimal import Decimal
from typing import Any, Callable
from uuid import UUID

logger = logging.getLogger(__name__)

_SCALARS: dict[Any, dict[str, Any]] = {
    str: {"type": "string"},
    bool: {"type": "boolean"},
    int: {"type": "integer"},
    float: {"type": "number"},
    type(None): {"type": "null"},
    datetime.datetime: {"type": "string", "format": "date-time"},
    datetime.date: {"type": "string", "format": "date"},
    datetime.time: {"type": "string"},
    Decimal: {"type": "string"},
    UUID: {"type": "string"},
}

_UNION_TYPES: tuple[Any, ...] = (typing.Union, types.UnionType)
# Key qualifiers that only wrap a field's type. ReadOnly is Python 3.13+.
_QUALIFIERS: tuple[Any, ...] = tuple(
    q for q in (getattr(typing, n, None) for n in ("NotRequired", "Required", "ReadOnly")) if q is not None
)


def _is_typeddict(tp: Any) -> bool:
    return typing.is_typeddict(tp)


def _is_tool_error(tp: Any) -> bool:
    """A refusal type: ``ToolError``, or a TypedDict whose ``error`` key is
    required and can never be empty (``error: str``, ``error: SomeDetail``).

    The dispatcher treats a truthy top-level ``error`` as a refusal and sends it
    as text only, so such a member of a return union never meets the schema and
    must not shape it. An ``error`` that may be None or Any is NOT a refusal:
    successes like a metric value report ``"error": null``.
    """
    from .server import ToolError

    if tp is ToolError:
        return True
    if not _is_typeddict(tp):
        return False
    try:
        hints = typing.get_type_hints(tp, include_extras=True)
    except Exception:
        return False
    hint = hints.get("error")
    if hint is None or not _is_required(tp, hint):
        return False
    while typing.get_origin(hint) in (typing.Annotated, *_QUALIFIERS):
        hint = typing.get_args(hint)[0]
    if hint is Any or hint is object:
        return False
    if typing.get_origin(hint) in _UNION_TYPES and type(None) in typing.get_args(hint):
        return False
    return True


def _is_required(td: Any, hint: Any) -> bool:
    """Whether a TypedDict key is required, read from its resolved annotation.

    Not from ``__required_keys__``: under ``from __future__ import annotations``
    (this codebase's default) the class is built while its annotations are
    still strings, so Python cannot see ``NotRequired[...]`` and lists every
    key as required.
    """
    origin = typing.get_origin(hint)
    if origin is typing.NotRequired:
        return False
    if origin is typing.Required:
        return True
    return bool(getattr(td, "__total__", True))


def schema_for_type(tp: Any, *, _seen: frozenset[Any] = frozenset()) -> dict[str, Any]:
    """The JSON Schema for one annotation (see the module docstring)."""
    out: dict[str, Any]
    if tp is Any or tp is object:
        return {}
    if tp in _SCALARS:
        return dict(_SCALARS[tp])

    origin = typing.get_origin(tp)
    args = typing.get_args(tp)

    if origin is typing.Annotated:
        out = schema_for_type(args[0], _seen=_seen)
        text = next((m for m in args[1:] if isinstance(m, str)), None)
        if text:
            out["description"] = text
        return out
    if origin in _QUALIFIERS:
        return schema_for_type(args[0], _seen=_seen)
    if origin is typing.Literal:
        values = list(args)
        out = {"enum": values}
        kinds = {type(v) for v in values}
        if len(kinds) == 1 and next(iter(kinds)) in _SCALARS:
            out["type"] = _SCALARS[next(iter(kinds))]["type"]
        return out
    if origin in _UNION_TYPES:
        members = [schema_for_type(a, _seen=_seen) for a in args if not _is_tool_error(a)]
        if any(m == {} for m in members):
            return {}
        if len(members) == 1:
            return members[0]
        # T | None and other unions of bare scalar types → a type list.
        if all(set(m) == {"type"} and isinstance(m["type"], str) for m in members):
            return {"type": [m["type"] for m in members]}
        return {"anyOf": members}
    homogeneous_tuple = origin is tuple and len(args) == 2 and args[1] is Ellipsis
    if origin in (list, set, frozenset, typing.Sequence) or homogeneous_tuple:
        item = schema_for_type(args[0], _seen=_seen) if args else {}
        return {"type": "array", "items": item}
    if origin is tuple:
        return {"type": "array"}
    if origin in (dict, typing.Mapping):
        value = schema_for_type(args[1], _seen=_seen) if len(args) == 2 else {}
        return {"type": "object", "additionalProperties": value} if value else {"type": "object"}
    if tp in (list, tuple, set):
        return {"type": "array"}
    if tp is dict:
        return {"type": "object"}
    if _is_typeddict(tp):
        if tp in _seen:  # a recursive TypedDict: stop, don't loop
            return {"type": "object"}
        hints = typing.get_type_hints(tp, include_extras=True)
        props = {k: schema_for_type(v, _seen=_seen | {tp}) for k, v in hints.items()}
        out = {"type": "object", "properties": props}
        required = sorted(k for k, v in hints.items() if _is_required(tp, v))
        if required:
            out["required"] = required
        doc = (tp.__doc__ or "").strip()
        if doc and not doc.startswith(f"{tp.__name__}("):  # skip the synthesized default doc
            out["description"] = doc.split("\n\n")[0].replace("\n", " ")
        return out

    logger.warning("MCP outputSchema: no JSON Schema mapping for %r; leaving it unconstrained", tp)
    return {}


def output_schema_from_annotation(fn: Callable[..., Any]) -> dict[str, Any] | None:
    """The outputSchema a handler's return annotation declares, or None.

    None when the handler has no return annotation, or one that is not a
    TypedDict (or a union whose non-error members are all TypedDicts): a plain
    ``dict[str, Any]`` promises nothing, so it declares nothing.
    """
    try:
        hints = typing.get_type_hints(fn, include_extras=True)
    except Exception:
        # An annotation that won't resolve (a name only imported under
        # TYPE_CHECKING, say) is not a schema; the tool just goes without one.
        logger.debug("MCP outputSchema: could not resolve the annotations of %r", fn)
        return None
    ret = hints.get("return")
    if ret is None:
        return None
    candidates = typing.get_args(ret) if typing.get_origin(ret) in _UNION_TYPES else (ret,)
    results = [c for c in candidates if not _is_tool_error(c)]
    if not results or not all(_is_typeddict(c) for c in results):
        return None
    if len(results) == 1:
        return schema_for_type(results[0])
    return {"type": "object", "anyOf": [schema_for_type(c) for c in results]}
