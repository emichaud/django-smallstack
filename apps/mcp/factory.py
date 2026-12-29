"""Auto-derive MCP tools from a CRUDView's existing configuration.

The factory walks `view_cls.actions` (filtered by `view_cls.mcp_actions` if
set) and emits one tool per action. Handlers are sync because they call the
Django ORM directly; the dispatcher in views.py supports both sync and
async handlers, so cross-cutting tools added via @tool can still be async.
Each tool reuses the same helpers
the REST API uses (serialize, apply_search, apply_filters, apply_ordering),
calls the CRUDView's tenancy hook (get_list_queryset), and respects the
existing form-based create/update path including `on_form_valid` side
effects. The goal is "what works on /api/<resource>/ also works on /mcp".
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpRequest, QueryDict

from apps.smallstack import row_versions
from apps.smallstack.api import (
    apply_filters,
    apply_ordering,
    apply_search,
    field_to_schema,
    serialize,
)
from apps.smallstack.audit import ADDITION, CHANGE, DELETION, log_write
from apps.smallstack.crud import Action, _apply_admin_filters
from apps.smallstack.form_bridge import build_form, merge_form_payload
from apps.smallstack.mixins import StaffRequiredMixin
from apps.smallstack.token_groups import model_refusal

from .server import TOOL_REGISTRY, ToolDef, current_context, tool

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_request(user) -> HttpRequest:
    """Minimal HttpRequest stand-in so CRUDView hooks see request.user.

    CRUDView.get_list_queryset(qs, request) reads request.user and request.GET
    for tenancy filtering. We synthesize both — GET stays empty because MCP
    tools pass filter args explicitly via the args dict, not query params.
    """
    req = HttpRequest()
    req.method = "GET"
    req.user = user
    req.GET = QueryDict("", mutable=False)
    req.META = {}
    return req


def _has_staff_mixin(view_cls) -> bool:
    return any(
        issubclass(m, StaffRequiredMixin) or getattr(m, "__name__", "") == "StaffRequiredMixin"
        for m in view_cls._resolved_mixins()
    )


def _permission_refusal(view_cls, request, action: str) -> dict[str, Any] | None:
    """A ``not_permitted`` error when the view checks Django model permissions
    (``model_permissions``) and the caller lacks ``action`` on its model, or
    the view is gated by something it doesn't hold (``required_permission``)
    or by a mixin MCP can't evaluate."""
    refusal = view_cls.off_page_refusal()
    if refusal:
        return _tool_error("not_permitted", refusal)
    if not view_cls.passes_required_permission(request):
        return _tool_error("not_permitted", f"you don't have {view_cls.missing_permission(request)}")
    # A group-limited token hears that it's the token, and which permission;
    # asked whatever has_model_permission (or an override) decides.
    limited = model_refusal(getattr(request, "user", None), view_cls._model(), action)
    if limited:
        return _tool_error("not_permitted", limited)
    if view_cls.has_model_permission(request, action):
        return None
    return _tool_error("not_permitted", f"you need the {action} permission on {view_cls.model.__name__}")


def _limited_gate(view_cls: Any, action: str) -> Callable[[Any], bool]:
    """What a group-limited token must pass to see and call this view's tool."""
    return lambda user: _permission_refusal(view_cls, _fake_request(user), action) is None


# Per-action verb prefix so the LLM sees distinct descriptions for each tool
# from the same CRUDView instead of five copies of the same `mcp_description`.
_ACTION_VERB = {
    Action.LIST:   "List ",
    Action.DETAIL: "Get a single ",
    Action.CREATE: "Create a new ",
    Action.UPDATE: "Update an existing ",
    Action.DELETE: "Delete a ",
}

#: Actions whose tool addresses exactly one row by identifier.
_SINGLE_OBJECT_ACTIONS = frozenset({Action.DETAIL, Action.UPDATE, Action.DELETE})


def _action_description(view_cls, action: Action, described_by: str | None = None) -> str:
    """Build the grammatically-correct per-action description for an MCP tool.

    LIST uses the plural noun; every other action uses singular. The user's
    `mcp_description` (when set) is appended as a tail clause via " — " so
    the LLM still sees the model-level hint without it bending the grammar
    of the auto-prefix.

    Resolution order:
    1. view_cls.mcp_descriptions[action] — explicit per-action override (wins)
    2. f"<verb><noun> — <mcp_description>" — auto-prefix + tail clause
    3. f"<verb><noun>"                     — auto-prefix only (no description set)

    For LIST, <noun> is mcp_plural or model._meta.verbose_name_plural.
    For DETAIL/CREATE/UPDATE/DELETE, <noun> is mcp_singular or verbose_name.
    """
    overrides = getattr(view_cls, "mcp_descriptions", None) or {}
    if action in overrides:
        return str(overrides[action])

    verb = _ACTION_VERB[action]
    if action == Action.LIST:
        noun = view_cls.mcp_plural or str(view_cls.model._meta.verbose_name_plural)
    else:
        noun = view_cls.mcp_singular or str(view_cls.model._meta.verbose_name)

    head = f"{verb}{noun}"
    about = view_cls.mcp_description
    if about and described_by and action in (Action.LIST, Action.DELETE):
        # A listing or a delete needs what the row is, not how to write each
        # field: the first sentence, and get_<x> carries the rest (OPS27: a
        # model's whole description was sent on all five of its tools).
        first, sep, rest = str(about).partition(". ")
        if rest:
            about = f"{first} ({described_by} describes it in full)"
    if about:
        out = f"{head} — {about}"
    else:
        out = head
    # Name the identifier in prose, not only in inputSchema. A model reasoning
    # from the previous tool's output ("it returned id: 2254") plus a prose
    # instruction is the documented HITL loop, and that loop failed on its first
    # call while `pk` was the only accepted key and the only place it was
    # written down.
    if action in _SINGLE_OBJECT_ACTIONS:
        out = f"{out}. Identify the row by its 'id' from list/get/create (alias 'pk')"
    return out


def _build_list_input_schema(view_cls) -> dict[str, Any]:
    """Map filter_fields + search_fields + ordering + limit into JSON Schema."""
    props: dict[str, Any] = {}

    if getattr(view_cls, "_resolve_search_fields", None):
        if view_cls._resolve_search_fields():
            props["q"] = {"type": "string", "description": "Text search across configured fields."}

    filter_fields = view_cls._resolve_filter_fields() if hasattr(view_cls, "_resolve_filter_fields") else []
    for fname in filter_fields:
        # Light schema — the helper accepts strings for booleans/dates already.
        props[fname] = {"type": "string", "description": f"Filter by {fname}."}

    # A ModelAdmin's SimpleListFilter classes, by their parameter_name.
    for list_filter in getattr(view_cls, "_admin_filter_classes", lambda: [])():
        props[list_filter.parameter_name] = {"type": "string", "description": f"Filter: {list_filter.title}."}

    props["ordering"] = {
        "type": "string",
        "description": "Comma-separated field names; prefix with '-' for descending.",
    }
    props["limit"] = {
        "type": "integer",
        "minimum": 1,
        "maximum": 200,
        "default": 50,
        "description": "Max rows to return (capped at 200).",
    }
    return {"type": "object", "properties": props, "additionalProperties": False}


# field_to_schema emits SmallStack-internal type names ("text", "fk", "datetime",
# "choice", …). MCP clients validate inputs against real JSON Schema, so each
# internal name maps to a valid JSON-Schema type here.
_JSON_SCHEMA_TYPES: dict[str, Any] = {
    "string": "string",
    "text": "string",
    "email": "string",
    "url": "string",
    "date": "string",
    "datetime": "string",
    "time": "string",
    "choice": "string",
    "multichoice": "array",
    "file": "string",
    "integer": "integer",
    "fk": "integer",
    "float": "number",
    "decimal": "number",
    "boolean": "boolean",
    # JSONField accepts any JSON value — native arrays/objects or a JSON-encoded string.
    "json": ["array", "object", "string"],
}


def _to_json_schema_prop(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert one field_to_schema dict to a valid JSON-Schema property."""
    internal = schema.get("type", "string")
    prop: dict[str, Any] = {"type": _JSON_SCHEMA_TYPES.get(internal, "string")}
    if internal == "choice" and schema.get("choices"):
        prop["enum"] = [c[0] for c in schema["choices"]]
    if internal == "multichoice":
        items: dict[str, Any] = {"type": "string"}
        if schema.get("choices"):
            items["enum"] = [c[0] for c in schema["choices"]]
        prop["items"] = items
        prop["description"] = "A list of choice keys (any subset of the allowed values)."
    if internal == "fk" and schema.get("related_model"):
        prop["description"] = f"Primary key of the related {schema['related_model']}."
    if schema.get("max_length") is not None:
        prop["maxLength"] = schema["max_length"]
    if schema.get("min_value") is not None:
        prop["minimum"] = schema["min_value"]
    if schema.get("max_value") is not None:
        prop["maximum"] = schema["max_value"]
    return prop


def _takes_a_string(field: forms.Field) -> bool:
    """Whether a list-valued form field also reads a single string as its list."""
    try:
        return isinstance(field.to_python("x"), list)
    except forms.ValidationError:
        return False


def _build_form_input_schema(view_cls, *, include_pk: bool = False) -> dict[str, Any]:
    """JSON Schema for create/update inputs, derived from form_class or fields."""
    form_class = view_cls.form_class or (
        view_cls._make_form_class() if hasattr(view_cls, "_make_form_class") else None
    )
    props: dict[str, Any] = {}
    required: list[str] = []

    if include_pk:
        # `id` is the wire name (serialize() emits it); `pk` is a permanent alias.
        props.update(_OBJECT_ID_SCHEMA)
        props.update(_IF_VERSION_SCHEMA)

    if form_class is not None:
        try:
            # Deliberately unscoped, and safe: this builds the *tool schema*,
            # which is generated once per process and shared by every caller, so
            # there is no one user to scope it to. It discloses nothing per-tenant
            # because `_field_to_schema` matches ModelChoiceField first and
            # reports an FK as {"type": "fk", "related_model": <ClassName>} —
            # only the related model's *name*, never its rows. (`enum` IS emitted,
            # but only for ChoiceField/TypedChoiceField, i.e. static TextChoices
            # like `visibility`.) Authorization of a submitted pk happens on the
            # user-scoped form in the create/update handlers below.
            form_instance = form_class()
            for fname, ffield in form_instance.fields.items():
                if isinstance(ffield, forms.FileField):
                    # A JSON-RPC argument can't carry a file, and the form reads
                    # uploads from request.FILES only — a string sent here was
                    # silently dropped. Leave it out; uploads go over REST
                    # (multipart). The read side still returns the file's URL.
                    continue
                schema = field_to_schema(fname, ffield, view_cls.model)
                props[fname] = _to_json_schema_prop(schema)
                if props[fname]["type"] == "array" and _takes_a_string(ffield):
                    # A list field that also reads one string (CalendarKeysField:
                    # "a,b"): the dispatcher's type check holds callers to the
                    # schema, so the schema says what the form takes (G3-6).
                    props[fname]["type"] = ["array", "string"]
                # A model default fills an absent field on create (merge_form_payload),
                # so the form's "required" doesn't bind the caller.
                if schema.get("required") and not include_pk and not _has_model_default(view_cls.model, fname):
                    required.append(fname)
        except Exception:
            logger.exception("Failed to introspect form_class for %s", view_cls)

    for fname, text in (getattr(view_cls, "mcp_field_descriptions", None) or {}).items():
        if fname in props:
            props[fname]["description"] = str(text)

    out: dict[str, Any] = {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }
    if include_pk:
        out["anyOf"] = [{"required": ["id"]}, {"required": ["pk"]}]
        lookup = getattr(view_cls, "mcp_lookup_field", None)
        if lookup:
            # Without an id it names the row; with one it's a new value.
            props.setdefault(lookup, {"type": "string", "description": f"The row's {lookup}, instead of id."})
            out["anyOf"].append({"required": [lookup]})
    return out


# ---------------------------------------------------------------------------
# Output schemas (outputSchema in tools/list)
# ---------------------------------------------------------------------------
#
# Clients validate a result's structuredContent against the tool's outputSchema
# and reject the whole result on a mismatch, so these promise only what every
# success satisfies. The envelopes (list's count/total/limit/results, delete's
# deleted/id) are fixed by the handlers below and typed exactly. A row is NOT:
# a view's api_row_for hook may reshape it, api_expand_fields turns an FK id
# into an object, and serialize() emits Decimal/UUID/duration as strings. So a
# row names its fields (with the model's label, which is what helps a model
# pick one) and leaves their types open; anything extra is allowed.


def _field_label(model: Any, name: str) -> str:
    try:
        field = model._meta.get_field(name)
    except Exception:
        return ""
    label = str(getattr(field, "verbose_name", "") or "")
    help_text = str(getattr(field, "help_text", "") or "")
    return f"{label}: {help_text}" if label and help_text else label


def _row_schema(view_cls: Any, *, detail: bool, described_by: str | None = None) -> dict[str, Any]:
    """The schema for one serialized row of ``view_cls``.

    ``described_by`` names the tool whose outputSchema carries the fields'
    descriptions (the model's ``get_<x>``): list/create/update return the same
    row, so they name its fields and point there instead of repeating every
    label (OPS27: the same ~60 field descriptions were sent three or four times
    per model, a fifth of tools/list).
    """
    props: dict[str, Any] = {"id": {"description": "Row id; pass it as `id` to the other tools."}}
    try:
        fields = (view_cls._get_detail_fields() or view_cls.fields) if detail else view_cls._get_list_fields()
        names = list(fields or []) + list(getattr(view_cls, "api_extra_fields", []) or [])
    except Exception:
        logger.exception("Could not read the fields of %s for its output schema", view_cls)
        names = []
    for name in names:
        if name in props:
            continue
        label = "" if described_by else _field_label(view_cls.model, name)
        props[name] = {"description": label} if label else {}
    if detail:
        props.setdefault(
            row_versions.RESULT_KEY,
            {"type": "string"}
            if described_by
            else {
                "type": "string",
                "description": "The row's version: pass it as if_version to update or delete only this version.",
            },
        )
    if described_by:
        props["id"] = {}
        return {
            "type": "object",
            "description": f"A row, as {described_by} returns it: its outputSchema describes each field.",
            "properties": props,
            "additionalProperties": True,
        }
    return {"type": "object", "properties": props, "additionalProperties": True}


def _list_output_schema(view_cls: Any, described_by: str | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "description": "Rows in this page."},
            "total": {"type": "integer", "description": "Rows matching the filters, across all pages."},
            "limit": {"type": "integer", "description": "The page size applied."},
            "results": {"type": "array", "items": _row_schema(view_cls, detail=False, described_by=described_by)},
        },
        "required": ["count", "total", "limit", "results"],
    }


_DELETE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "deleted": {"type": "boolean", "const": True},
        "id": {"description": "The deleted row's id."},
        "pk": {"description": "Same as id."},
        "also_removed": {"description": "What else went with it, when the view reports cascaded changes."},
    },
    "required": ["deleted", "id"],
}


# ---------------------------------------------------------------------------
# Tool builders (one per Action)
# ---------------------------------------------------------------------------


def _shown(view_cls, request, data: dict) -> dict:
    """The row as the caller may see it (a CRUDView's ``api_row_for``; REST's ``_shown``)."""
    hook = getattr(view_cls, "api_row_for", None)
    return hook(request, data) if hook is not None else data


def _build_list_tool(view_cls, *, base: str, described_by: str | None = None):
    name = f"list_{base}"

    def handler(args: dict[str, Any]):
        ctx = current_context()
        request = _fake_request(ctx.user)
        refused = _permission_refusal(view_cls, request, "view")
        if refused:
            return refused

        qs = view_cls._get_queryset()
        qs = view_cls.get_list_queryset(qs, request)

        # Search
        q = (args.get("q") or "").strip() if isinstance(args.get("q"), str) else ""
        if q and hasattr(view_cls, "_resolve_search_fields") and view_cls._resolve_search_fields():
            request.GET = QueryDict(f"q={q}", mutable=False)
            qs = apply_search(qs, request, view_cls)

        # Filter — push known filter fields through the GET path the helper expects.
        filter_fields = view_cls._resolve_filter_fields() if hasattr(view_cls, "_resolve_filter_fields") else []
        get_pairs = []
        for fname in filter_fields:
            if fname in args and args[fname] not in (None, ""):
                get_pairs.append(f"{fname}={args[fname]}")
        if get_pairs:
            request.GET = QueryDict("&".join(get_pairs), mutable=False)
            qs = apply_filters(qs, request, view_cls)

        admin_filter_names = [f.parameter_name for f in getattr(view_cls, "_admin_filter_classes", lambda: [])()]
        if admin_filter_names:
            params = {n: [str(args[n])] for n in admin_filter_names if args.get(n) not in (None, "")}
            qs = _apply_admin_filters(qs, request, view_cls, params)

        # Ordering
        ordering = (args.get("ordering") or "").strip() if isinstance(args.get("ordering"), str) else ""
        if ordering:
            allowed = set(view_cls._get_list_fields()) | set(getattr(view_cls, "api_extra_fields", []))
            qs = apply_ordering(qs, ordering, allowed)

        # Limit
        limit = args.get("limit", 50)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return _tool_error("invalid_argument", f"limit must be a whole number, not {limit!r}")
        if limit < 1:
            return _tool_error("invalid_argument", f"limit must be at least 1, not {limit}")
        limit = min(limit, 200)

        fields = view_cls._get_list_fields()
        extra = getattr(view_cls, "api_extra_fields", [])
        expand = set(getattr(view_cls, "api_expand_fields", []) or [])
        # The pk breaks ties, so "the first N" is the same N on every call (P1-7).
        from apps.smallstack.pagination import total_order

        qs = total_order(qs)
        rows = list(qs[:limit])
        # count is this page; total is how many match, so a capped page says so.
        return {
            "count": len(rows),
            "total": qs.count(),
            "limit": limit,
            "results": [_shown(view_cls, request, serialize(obj, fields, extra, expand)) for obj in rows],
        }

    desc = _action_description(view_cls, Action.LIST, described_by)
    schema = _build_list_input_schema(view_cls)
    requires = "staff" if _has_staff_mixin(view_cls) else None
    return tool(
        name,
        desc,
        schema,
        requires_access=requires,
        output_schema=_list_output_schema(view_cls, described_by),
        limited_gate=_limited_gate(view_cls, "view"),
    )(handler)


# --- the single-object identifier -------------------------------------------
#
# `serialize()` emits the row's identity as **"id"** (apps/smallstack/api.py's
# `_serialize`), and three hand-written tools (`logs_get`,
# `runbook_get_document`, `decide_approval`) accept `id`. The generated
# get_/update_/delete_ tools accepted only `pk`, so an agent that did the
# obvious thing — take the `id` the previous tool returned and pass it to the
# next — got `{"error": "pk is required"}` on its first call. In approvals that
# was actively mis-instructed: `request_approval`'s own description says "poll
# get_approval with that id".
#
# Fix: `id` is the wire name everywhere; `pk` stays a permanent alias so no
# existing client breaks.

# Refusals carry a machine-readable `code` so a model can branch on the KIND of
# failure instead of pattern-matching English. `isError` (set by the dispatcher
# from the presence of this "error" key) already separates failure from success;
# without a code, an agent still cannot tell not-found from not-permitted from
# bad-argument on a generated tool. The hand-written approvals tools already
# answer in this shape (the harness asserts it); this brings it to the ~12
# apps' worth of GENERATED tools, where the three cases were already
# distinguished in code but never named.
#
# Codes are a closed vocabulary — add to it deliberately, since agents branch on
# these strings: invalid_argument · not_found · not_permitted · validation_error
# · conflict · unsupported · rate_limited (the dispatcher's, for a token over its
# API rate limit: apps/smallstack/rate_limits.py).
def _tool_error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, **extra}}


_OBJECT_ID_SCHEMA = {
    "id": {
        "type": "integer",
        "description": "Row id (from list/get/create).",
    },
    "pk": {
        "type": "integer",
        "description": "Alias of id.",
    },
}


_IF_VERSION_SCHEMA = {
    row_versions.ARGUMENT: {
        "type": "string",
        "description": (
            "The row_version you read: saved only if the row is unchanged since, else 'conflict'."
        ),
    },
}


def _versioned(obj: Any, out: dict[str, Any]) -> dict[str, Any]:
    """``out`` with the row's stored version, for the caller's next ``if_version``."""
    version = row_versions.version_of(obj)
    return {**out, row_versions.RESULT_KEY: version} if version else out


def _version_conflict(exc: row_versions.VersionMismatch) -> dict[str, Any]:
    # The message names the current version; the refusal keeps the one shape.
    return _tool_error("conflict", str(exc))


def _object_id_schema(view_cls=None, *, versioned: bool = False) -> dict[str, Any]:
    """Input schema for a tool that addresses exactly one row.

    Both keys are declared and exactly one is required, expressed as ``anyOf``
    so ``additionalProperties: false`` still holds and a client that hedges by
    sending both is not a schema violation. A view with ``mcp_lookup_field``
    also takes its natural key, the name the other tools use for the row.
    """
    props = dict(_OBJECT_ID_SCHEMA)
    if versioned:
        props.update(_IF_VERSION_SCHEMA)
    any_of = [{"required": ["id"]}, {"required": ["pk"]}]
    lookup = getattr(view_cls, "mcp_lookup_field", None)
    if lookup:
        props[lookup] = {"type": "string", "description": f"The row's {lookup}, instead of id."}
        any_of.append({"required": [lookup]})
    return {
        "type": "object",
        "properties": props,
        "anyOf": any_of,
        "additionalProperties": False,
    }


def _object_id(args: dict[str, Any]) -> Any:
    """Read the row identifier, accepting either spelling. ``id`` wins."""
    pk = args.get("id")
    if pk is None:
        pk = args.get("pk")
    return pk


def _fetch_one(view_cls, args: dict[str, Any], request) -> Any:
    """Resolve one row for a generated single-object tool.

    Returns the instance, or an error dict ready to return to the caller. Applies
    both halves of the single-object read contract: ``get_detail_queryset``
    (scoping — a row you cannot see is "not found") and
    ``check_object_permission`` (authorization), so a CRUDView that
    expresses ownership in the hook is protected over MCP too.
    """
    pk = _object_id(args)
    lookup = getattr(view_cls, "mcp_lookup_field", None)
    natural = args.get(lookup) if lookup and pk is None else None
    if pk is None and natural in (None, ""):
        hint = f"id or {lookup} is required" if lookup else "id is required (alias: pk)"
        return _tool_error("invalid_argument", hint)
    qs = view_cls.get_detail_queryset(view_cls._get_queryset(), request)
    named = f"{lookup}={natural!r}" if pk is None else f"id={pk}"
    where: dict[str, Any] = {"pk": pk} if pk is not None else {str(lookup): natural}
    try:
        obj = qs.get(**where)
    except (view_cls.model.DoesNotExist, ValueError, TypeError, ValidationError):
        hint = ""
        if pk is None and hasattr(view_cls, "mcp_not_found_hint"):
            hint = view_cls.mcp_not_found_hint(natural, request) or ""
        return _tool_error("not_found", f"{view_cls.model.__name__} {named} not found{hint}")
    try:
        view_cls.check_object_permission(obj, request)
    except (PermissionDenied, Http404):
        # Existence-hiding: an agent that may not touch the row is told the same
        # thing as an agent naming a row that isn't there.
        return _tool_error("not_found", f"{view_cls.model.__name__} {named} not found")
    return obj


def _has_model_default(model, name: str) -> bool:
    try:
        field = model._meta.get_field(name)
    except Exception:
        return False
    return field.has_default() and field.get_default() is not None


def _build_get_tool(view_cls, *, singular: str):
    name = f"get_{singular}"

    def handler(args: dict[str, Any]):
        ctx = current_context()
        request = _fake_request(ctx.user)
        refused = _permission_refusal(view_cls, request, "view")
        if refused:
            return refused
        obj = _fetch_one(view_cls, args, request)
        if isinstance(obj, dict):
            return obj
        fields = view_cls._get_detail_fields() or view_cls.fields
        extra = getattr(view_cls, "api_extra_fields", [])
        expand = set(getattr(view_cls, "api_expand_fields", []) or [])
        return _versioned(obj, _shown(view_cls, request, serialize(obj, fields, extra, expand)))

    schema = _object_id_schema(view_cls)
    desc = _action_description(view_cls, Action.DETAIL)
    requires = "staff" if _has_staff_mixin(view_cls) else None
    out = _row_schema(view_cls, detail=True)
    return tool(
        name, desc, schema, requires_access=requires, output_schema=out, limited_gate=_limited_gate(view_cls, "view")
    )(handler)


def _build_create_tool(view_cls, *, singular: str, described_by: str | None = None):
    name = f"create_{singular}"

    def handler(args: dict[str, Any]):
        ctx = current_context()
        request = _fake_request(ctx.user)
        refused = _permission_refusal(view_cls, request, "add")
        if refused:
            return refused
        form_class = view_cls.form_class or (
            view_cls._make_form_class() if hasattr(view_cls, "_make_form_class") else None
        )
        if form_class is None:
            return _tool_error("unsupported", "no form_class available")
        # Native JSON args pass straight through (arrays/objects stay native);
        # omitted fields fall back to model defaults, mirroring REST create.
        # user= so a form that scopes its ModelChoiceField querysets does so
        # here too: a create has no object for can_update/check_object_permission
        # to inspect, so the form is the only authorization gate on this path.
        form = build_form(
            form_class,
            merge_form_payload(form_class, args, fill_defaults=True),
            user=ctx.user,
        )
        if not form.is_valid():
            return _tool_error("validation_error", "the submitted fields are not valid", fields=form.errors)
        obj = form.save()
        view_cls.on_form_valid(request, form, obj, is_create=True)
        log_write(ctx.user, obj, ADDITION, "MCP")
        fields = view_cls._get_detail_fields() or view_cls.fields
        extra = getattr(view_cls, "api_extra_fields", [])
        expand = set(getattr(view_cls, "api_expand_fields", []) or [])
        return _versioned(obj, _shown(view_cls, request, serialize(obj, fields, extra, expand)))

    schema = _build_form_input_schema(view_cls)
    desc = _action_description(view_cls, Action.CREATE)
    requires = "staff" if _has_staff_mixin(view_cls) else None
    out = _row_schema(view_cls, detail=True, described_by=described_by)
    # Adds a row, changing none (MCP annotations: server.tool_annotations).
    return tool(
        name,
        desc,
        schema,
        write=True,
        requires_access=requires,
        output_schema=out,
        annotations={"destructiveHint": False},
        limited_gate=_limited_gate(view_cls, "add"),
    )(handler)


def _build_update_tool(view_cls, *, singular: str, described_by: str | None = None):
    name = f"update_{singular}"

    def handler(args: dict[str, Any]):
        ctx = current_context()
        request = _fake_request(ctx.user)
        refused = _permission_refusal(view_cls, request, "change")
        if refused:
            return refused
        obj = _fetch_one(view_cls, args, request)
        if isinstance(obj, dict):
            return obj

        if not view_cls.can_update(obj, request):
            return _tool_error("not_permitted", "update not permitted")

        expected = args.get(row_versions.ARGUMENT) or None
        if expected is None:
            return _update(view_cls, obj, args, request, ctx)
        from django.db import transaction

        with transaction.atomic():
            try:
                row_versions.check(obj, str(expected))
            except row_versions.VersionMismatch as exc:
                return _version_conflict(exc)
            return _update(view_cls, obj, args, request, ctx)

    schema = _build_form_input_schema(view_cls, include_pk=True)
    desc = _action_description(view_cls, Action.UPDATE)
    requires = "staff" if _has_staff_mixin(view_cls) else None
    out = _row_schema(view_cls, detail=True, described_by=described_by)
    return tool(
        name,
        desc,
        schema,
        write=True,
        requires_access=requires,
        output_schema=out,
        limited_gate=_limited_gate(view_cls, "change"),
    )(handler)


def _update(view_cls, obj: Any, args: dict[str, Any], request, ctx) -> dict[str, Any]:
    """The update itself: the form, its save and the audit (inside the row
    version check's transaction when the caller sent ``if_version``)."""
    form_class = view_cls.form_class or view_cls._make_form_class()

    # Mirror api.py's PATCH merge: existing fields (native values) overlaid
    # with incoming args — a populated JSONField round-trips unchanged.
    merged = merge_form_payload(
        form_class,
        {k: v for k, v in args.items() if k not in ("pk", "id", row_versions.ARGUMENT)},
        instance=obj,
        instance_fields=view_cls.fields or view_cls._get_detail_fields(),
    )

    form = build_form(form_class, merged, instance=obj, user=ctx.user)
    if not form.is_valid():
        if getattr(form, "conflict", False):  # changed since the caller read it (REST: 409)
            message = "the row changed since you read it; nothing was saved"
            return _tool_error("conflict", message, fields=form.errors)
        return _tool_error("validation_error", "the submitted fields are not valid", fields=form.errors)
    from apps.smallstack.exceptions import Conflict

    try:
        obj = form.save()
    except Conflict as exc:  # changed between the form's check and the write (X1-1)
        return _tool_error("conflict", str(exc), fields={exc.field: [str(exc)]})
    view_cls.on_form_valid(request, form, obj, is_create=False)
    log_write(ctx.user, obj, CHANGE, "MCP")
    fields = view_cls._get_detail_fields() or view_cls.fields
    extra = getattr(view_cls, "api_extra_fields", [])
    expand = set(getattr(view_cls, "api_expand_fields", []) or [])
    result = _versioned(obj, _shown(view_cls, request, serialize(obj, fields, extra, expand)))
    # A field the form locks (a code-defined schedule's description) is named,
    # as REST names it, so a success isn't read as "everything I sent was
    # applied" (G3-7).
    ignored = sorted(k for k in args if k in form.fields and getattr(form.fields[k], "disabled", False))
    return {**result, "ignored": ignored} if ignored else result


def _build_delete_tool(view_cls, *, singular: str, described_by: str | None = None):
    name = f"delete_{singular}"

    def handler(args: dict[str, Any]):
        ctx = current_context()
        request = _fake_request(ctx.user)
        refused = _permission_refusal(view_cls, request, "delete")
        if refused:
            return refused
        obj = _fetch_one(view_cls, args, request)
        if isinstance(obj, dict):
            return obj
        if not view_cls.can_delete(obj, request):
            return _tool_error("not_permitted", "delete not permitted")
        try:
            view_cls.check_cascade_permission(obj, request)
        except PermissionDenied as exc:
            return _tool_error("not_permitted", str(exc))
        pk = obj.pk
        from django.db import transaction

        with transaction.atomic():
            try:  # if_version: delete only the version the caller read
                row_versions.check(obj, args.get(row_versions.ARGUMENT) or None)
            except row_versions.VersionMismatch as exc:
                return _version_conflict(exc)
            log_write(ctx.user, obj, DELETION, "MCP")  # before delete — obj.pk needed
            view_cls.on_delete(request, obj)
            obj.delete()
        # Both spellings on the way out, so a caller that sent `pk` still finds it.
        out = {"deleted": True, "id": pk, "pk": pk}
        # What else went with it (an on_delete hook may set this), so a caller
        # learns about cascaded changes from the answer, not from a later read.
        effects = getattr(request, "delete_effects", None)
        if effects:
            out["also_removed"] = effects
        return out

    schema = _object_id_schema(view_cls, versioned=True)
    desc = _action_description(view_cls, Action.DELETE, described_by)
    requires = "staff" if _has_staff_mixin(view_cls) else None
    # Gone after the first call; a second changes nothing (it answers not_found).
    return tool(
        name,
        desc,
        schema,
        write=True,
        requires_access=requires,
        output_schema=_DELETE_OUTPUT_SCHEMA,
        annotations={"destructiveHint": True, "idempotentHint": True},
        limited_gate=_limited_gate(view_cls, "delete"),
    )(
        handler
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def register_mcp_tools_from_crudview(view_cls) -> list[str]:
    """Emit MCP tools for one CRUDView. Returns list of tool names registered.

    Idempotent: a name already in TOOL_REGISTRY is skipped (the @tool decorator
    logs a warning and bails). Safe to call multiple times.
    """
    if not getattr(view_cls, "enable_mcp", False):
        return []
    if view_cls.model is None:
        return []

    def _slug(value) -> str:
        return str(value).lower().replace(" ", "_").replace("/", "_").replace("-", "_")

    # Naming: explicit mcp_plural/mcp_singular win; otherwise fall back to the
    # historical defaults (url_base for the list verb, verbose_name for the
    # singular verbs). Keeping the fallback in place means existing CRUDViews
    # produce the same tool names they did before this knob existed.
    base = _slug(
        view_cls.mcp_plural
        or view_cls.url_base
        or view_cls.model._meta.verbose_name_plural
    )
    singular = _slug(view_cls.mcp_singular or view_cls.model._meta.verbose_name)

    selected = view_cls.mcp_actions if view_cls.mcp_actions is not None else view_cls.actions
    selected_set = set(selected)
    registered: list[str] = []

    wants_get = Action.DETAIL in view_cls.actions or view_cls.mcp_actions is not None
    has_get = wants_get and Action.DETAIL in selected_set
    # The row's fields are described once, on get_<x>; the others point there.
    described_by = f"get_{singular}" if has_get else None
    if Action.LIST in view_cls.actions and Action.LIST in selected_set:
        _build_list_tool(view_cls, base=base, described_by=described_by)
        # Append the registered tool name (``list_<base>``), not the inner
        # handler's ``__name__`` — they differ, which previously dropped the list
        # tool from this function's reported names even though it registered fine.
        registered.append(f"list_{base}")
    # An explicit mcp_actions may ask for get_<singular> on a view with no HTML
    # detail page (its own page lives elsewhere); the REST detail GET has the
    # same read contract and doesn't depend on that page either.
    if has_get:
        _build_get_tool(view_cls, singular=singular)
        registered.append(f"get_{singular}")
    if Action.CREATE in view_cls.actions and Action.CREATE in selected_set:
        _build_create_tool(view_cls, singular=singular, described_by=described_by)
        registered.append(f"create_{singular}")
    if Action.UPDATE in view_cls.actions and Action.UPDATE in selected_set:
        _build_update_tool(view_cls, singular=singular, described_by=described_by)
        registered.append(f"update_{singular}")
    if Action.DELETE in view_cls.actions and Action.DELETE in selected_set:
        _build_delete_tool(view_cls, singular=singular, described_by=described_by)
        registered.append(f"delete_{singular}")

    # Filter out duplicates that the decorator skipped (already in registry
    # from a prior call). Compare against the actual registry state.
    return [n for n in registered if n in TOOL_REGISTRY]


def get_view_for_tool(tool_name: str):
    """Reverse lookup — not used by HTTP, but handy for debugging/doctor."""
    return TOOL_REGISTRY.get(tool_name)


__all__ = [
    "register_mcp_tools_from_crudview",
    "get_view_for_tool",
    "ToolDef",
]
