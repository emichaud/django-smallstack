"""OpenAPI 3.0.3 spec generator for SmallStack API.

Reads the ``_api_registry`` populated by ``build_api_urls()`` and produces a
standard OpenAPI document.  The single public entry point is
``build_openapi_spec()``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apps.smallstack.crud import CRUDView

# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------

_TYPE_MAP: dict[str, dict[str, str]] = {
    "string": {"type": "string"},
    "text": {"type": "string"},
    "integer": {"type": "integer"},
    "float": {"type": "number", "format": "float"},
    "decimal": {"type": "number"},
    "boolean": {"type": "boolean"},
    "date": {"type": "string", "format": "date"},
    "datetime": {"type": "string", "format": "date-time"},
    "time": {"type": "string", "format": "time"},
    "email": {"type": "string", "format": "email"},
    "url": {"type": "string", "format": "uri"},
    "fk": {"type": "integer"},
    "file": {"type": "string", "format": "binary"},
    # JSONField: any JSON value (array/object/scalar). An empty schema means
    # "any type" in OpenAPI 3.0.3, which is exactly right.
    "json": {},
}


#: ``?limit=`` pages a REST list as ``?page_size=`` does (the MCP ``list_*`` tools' name).
_LIMIT_ALIAS_PARAM: dict = {
    "name": "limit",
    "in": "query",
    "schema": {"type": "integer"},
    "description": "Alias of page_size",
}


def _smallstack_type_to_openapi(field_schema: dict[str, Any]) -> dict[str, Any]:
    """Convert a SmallStack field schema dict to an OpenAPI property dict."""
    st = field_schema.get("type", "string")
    base: dict[str, Any] = dict(_TYPE_MAP.get(st, {"type": "string"}))

    if st == "choice" and "choices" in field_schema:
        base["type"] = "string"
        base["enum"] = [c[0] for c in field_schema["choices"]]

    if st == "multichoice":
        base = {"type": "array", "items": {"type": "string"}}
        if "choices" in field_schema:
            base["items"]["enum"] = [c[0] for c in field_schema["choices"]]

    if st == "fk" and "related_model" in field_schema:
        base["description"] = f"FK → {field_schema['related_model']}"

    return base


# ---------------------------------------------------------------------------
# Schema builders
# ---------------------------------------------------------------------------


#: An FK the response expands (``api_expand_fields``, or ``?expand=``): the
#: related row's id and its display name, as ``_serialize`` writes it.
_EXPANDED_FK = {
    "type": "object",
    "properties": {"id": {"type": "integer"}, "name": {"type": "string"}},
}


def _model_field(model, name: str):
    try:
        return model._meta.get_field(name)
    except Exception:
        return None


def _as_read(model, name: str, prop: dict, expanded: set[str]) -> dict:
    """*prop* as a response carries it (REF26): an FK named in the view's
    ``api_expand_fields`` is ``{"id", "name"}``, not an integer, and a column
    that may be NULL is ``nullable`` (``_serialize`` writes ``None`` as null)."""
    field = _model_field(model, name)
    if field is not None and getattr(field, "is_relation", False) and name in expanded:
        prop = {**_EXPANDED_FK, **({"description": prop["description"]} if "description" in prop else {})}
    # A file with none attached is written as null too (``_serialize``), and a
    # file read back is its URL, not the upload's binary.
    is_file = field is not None and field.get_internal_type() in ("FileField", "ImageField")
    if is_file:
        prop = {k: v for k, v in prop.items() if k != "format"} | {"format": "uri"}
    if field is not None and (getattr(field, "null", False) or is_file) and prop:
        prop = {**prop, "nullable": True}
    return prop


def _build_crud_schema(crud_config, *, write: bool = False) -> dict:
    """Generate an OpenAPI component schema for a model's fields.

    Two schemas per model (REF26), because a row read and a row written are not
    the same shape: ``<Model>`` is what a response carries (an expanded FK is an
    object, a NULL column is ``nullable``, a list row carries only the list
    columns, so nothing is ``required``), and ``<Model>Input`` is what a write
    takes (FKs as ids, the form's required fields).
    """
    from .api import _field_to_schema, _model_field_type

    form_class = crud_config.form_class or crud_config._make_form_class()
    form = form_class()
    model = crud_config.model
    expanded = set(getattr(crud_config, "api_expand_fields", None) or ())

    properties: dict[str, dict] = {"id": {"type": "integer", "readOnly": True}}
    required: list[str] = []

    for name, form_field in form.fields.items():
        field_info = _field_to_schema(name, form_field, model)
        prop = _smallstack_type_to_openapi(field_info)
        if field_info.get("max_length"):
            prop["maxLength"] = field_info["max_length"]
        if field_info.get("min_value") is not None:
            prop["minimum"] = field_info["min_value"]
        if field_info.get("max_value") is not None:
            prop["maximum"] = field_info["max_value"]
        if form_field.help_text and "description" not in prop:
            # The form's own help: for a JSON field it is the only word on its shape.
            prop["description"] = str(form_field.help_text)
        properties[name] = prop if write else _as_read(model, name, prop, expanded)
        if field_info.get("required"):
            required.append(name)

    if write:
        schema: dict = {"type": "object", "properties": properties}
        if required:
            schema["required"] = required
        return schema

    # Append api_extra_fields as read-only
    for name in getattr(crud_config, "api_extra_fields", []):
        if name in properties:
            # Already a form field: writable, with its own description. Listing it
            # as an extra only puts it on list rows too; it isn't read-only.
            continue
        field = _model_field(model, name)
        if field is None:
            # A property or method (a dashboard's ``sharing``): its value can be
            # any JSON, and saying "string" was wrong for every one that isn't.
            prop = {}
        elif field.get_internal_type() == "JSONField":
            prop = {}
        else:
            prop = dict(_TYPE_MAP.get(_model_field_type(model, name), {"type": "string"}))
        prop = _as_read(model, name, prop, expanded)
        prop["readOnly"] = True
        properties[name] = prop

    return {"type": "object", "properties": properties}


def _build_list_response_schema(ref_name: str) -> dict:
    """Build the paginated envelope schema referencing a component."""
    return {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "page": {"type": "integer"},
            "total_pages": {"type": "integer"},
            "next": {"type": "string", "nullable": True},
            "previous": {"type": "string", "nullable": True},
            "results": {
                "type": "array",
                "items": {"$ref": f"#/components/schemas/{ref_name}"},
            },
        },
    }


def _build_error_schema() -> dict:
    """Standard error envelope."""
    return {
        "type": "object",
        "required": ["error"],
        "properties": {
            "error": {
                "type": "object",
                "required": ["code", "message"],
                "description": "The one error envelope (apps/smallstack/error_envelope.py).",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "invalid_argument, validation_error, not_authenticated, not_permitted, "
                        "not_found, method_not_allowed, conflict, rate_limited, unsupported or internal_error.",
                    },
                    "message": {"type": "string"},
                    "fields": {
                        "type": "object",
                        "description": "A bad form's messages, by field.",
                        "additionalProperties": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
            "errors": {
                "type": "object",
                "description": "Deprecated: the same messages as {field or __all__: [...]}; read error instead.",
                "additionalProperties": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
        },
    }


# ---------------------------------------------------------------------------
# Operation-object builders — collapse the repeated OpenAPI boilerplate
# (``content → application/json → schema`` wrappers) that otherwise balloons
# the path builders. Purely structural; output is byte-for-byte equivalent.
# ---------------------------------------------------------------------------


def _json_content(schema: dict) -> dict:
    """An OpenAPI ``application/json`` content object wrapping ``schema``."""
    return {"application/json": {"schema": schema}}


def _response(description: str, schema: dict | None = None) -> dict:
    """An OpenAPI response object, with an optional JSON body ``schema``."""
    resp: dict = {"description": description}
    if schema is not None:
        resp["content"] = _json_content(schema)
    return resp


def _request_body(schema: dict, *, required: bool = False) -> dict:
    """An OpenAPI ``requestBody`` wrapping a JSON ``schema``."""
    body: dict = {}
    if required:
        body["required"] = True
    body["content"] = _json_content(schema)
    return body


def _object_schema(properties: dict, *, required: list[str] | None = None) -> dict:
    """A JSON-Schema ``object`` with ``properties`` and optional ``required``."""
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


# A path parameter that reappears across every /users/{id}/... auth endpoint.
_ID_PATH_PARAM: dict = {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}


def _build_crud_paths(crud_config, list_url_name: str) -> dict[str, dict]:
    """Generate path objects for a single CRUDView (list + detail)."""
    from django.urls import reverse

    from .api import _get_methods_from_actions
    from .crud import Action

    list_url = reverse(list_url_name)
    detail_url = list_url.rstrip("/") + "/{id}/"
    model_name = crud_config.model.__name__
    ref = f"#/components/schemas/{model_name}"
    ref_schema = {"$ref": ref}
    input_schema = {"$ref": f"#/components/schemas/{model_name}Input"}
    error_ref = {"$ref": "#/components/schemas/Error"}
    methods = _get_methods_from_actions(crud_config)
    actions = set(crud_config.actions)
    tag = model_name

    paths: dict[str, dict] = {}

    # List endpoint
    list_ops: dict[str, dict] = {}
    if "GET" in methods and Action.LIST in actions:
        parameters: list[dict] = [
            {"name": "page", "in": "query", "schema": {"type": "integer"}},
            {"name": "page_size", "in": "query", "schema": {"type": "integer"}},
            *([] if "limit" in crud_config._resolve_filter_fields() else [_LIMIT_ALIAS_PARAM]),
            {
                "name": "ordering",
                "in": "query",
                "schema": {"type": "string"},
                "description": "Comma-separated fields, prefix with - for descending",
            },
        ]
        search_fields = crud_config._resolve_search_fields()
        if search_fields:
            from .crud import split_search_field

            parameters.append(
                {
                    "name": "q",
                    "in": "query",
                    "schema": {"type": "string"},
                    "description": f"Search {', '.join(split_search_field(f)[0] for f in search_fields)}",
                },
            )
            if "search" not in crud_config._resolve_filter_fields():
                parameters.append(
                    {"name": "search", "in": "query", "schema": {"type": "string"}, "description": "Alias of q"},
                )

        # Filter parameters
        filter_fields = crud_config._resolve_filter_fields()
        for field_name in filter_fields:
            parameters.append(
                {
                    "name": field_name,
                    "in": "query",
                    "schema": {"type": "string"},
                    "description": f"Filter by {field_name}",
                },
            )

        # Expand parameter
        expand_fields = getattr(crud_config, "api_expand_fields", [])
        if expand_fields:
            parameters.append(
                {
                    "name": "expand",
                    "in": "query",
                    "schema": {"type": "string"},
                    "description": f"Comma-separated FK fields to expand: {', '.join(expand_fields)}",
                },
            )

        # Export format parameter
        export_formats = getattr(crud_config, "export_formats", [])
        if export_formats:
            parameters.append(
                {
                    "name": "format",
                    "in": "query",
                    "schema": {"type": "string", "enum": list(export_formats)},
                    "description": "Export format (returns file download)",
                },
            )

        # Aggregation parameters
        agg_fields = getattr(crud_config, "api_aggregate_fields", [])
        if agg_fields:
            for agg in ["sum", "avg", "min", "max"]:
                parameters.append(
                    {
                        "name": agg,
                        "in": "query",
                        "schema": {"type": "string"},
                        "description": f"Compute {agg} of a numeric field ({', '.join(agg_fields)})",
                    },
                )
            parameters.append(
                {
                    "name": "count_by",
                    "in": "query",
                    "schema": {"type": "string"},
                    "description": "Group counts by field",
                },
            )
        list_ops["get"] = {
            "tags": [tag],
            "summary": f"List {model_name} records",
            "parameters": parameters,
            "security": [{"bearerAuth": []}],
            "responses": {
                "200": _response("Paginated list", _build_list_response_schema(model_name)),
            },
        }

    if "POST" in methods and Action.CREATE in actions:
        list_ops["post"] = {
            "tags": [tag],
            "summary": f"Create a {model_name}",
            "security": [{"bearerAuth": []}],
            "requestBody": _request_body(input_schema, required=True),
            "responses": {
                "201": _response("Created", ref_schema),
                "400": _response("Validation error", error_ref),
            },
        }

    if list_ops:
        paths[list_url] = list_ops

    # Detail endpoint
    detail_ops: dict[str, dict] = {}
    detail_params = [
        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
    ]

    # Row versions (row_versions.py): a single-row answer carries the row's
    # version as its ETag; a write that sends it back in If-Match is made only
    # while the row is still at that version, else 412 and nothing is saved.
    etag_header = {
        "ETag": {
            "description": "The row's version. Send it back in If-Match to update or delete only this version.",
            "schema": {"type": "string"},
        }
    }
    if_match = {
        "name": "If-Match",
        "in": "header",
        "required": False,
        "description": "The ETag you read: the write is made only if the row hasn't changed since (else 412).",
        "schema": {"type": "string"},
    }
    write_params = [*detail_params, if_match]
    changed = _response("The row changed since you read it (its ETag differs); nothing was saved", error_ref)

    def _versioned(response: dict) -> dict:
        return {**response, "headers": etag_header}

    # The REST detail route answers GET whenever it exists, HTML detail page or not.
    if actions & {Action.DETAIL, Action.UPDATE, Action.DELETE}:
        detail_ops["get"] = {
            "tags": [tag],
            "summary": f"Get a {model_name}",
            "parameters": detail_params,
            "security": [{"bearerAuth": []}],
            "responses": {
                "200": _versioned(_response("Detail", ref_schema)),
                "404": _response("Not found"),
            },
        }

    # A CRUDView's own refusals on update, e.g. {"409": "changed since you read it"}.
    extra_responses = getattr(crud_config, "api_update_responses", None) or {}
    update_extra = {code: _response(text, error_ref) for code, text in extra_responses.items()}
    if Action.UPDATE in actions:
        detail_ops["put"] = {
            "tags": [tag],
            "summary": f"Update a {model_name}",
            "parameters": write_params,
            "security": [{"bearerAuth": []}],
            "requestBody": _request_body(input_schema, required=True),
            "responses": {
                "200": _versioned(_response("Updated", ref_schema)),
                "400": _response("Validation error", error_ref),
                "412": changed,
                **update_extra,
            },
        }
        detail_ops["patch"] = {
            "tags": [tag],
            "summary": f"Partially update a {model_name}",
            "parameters": write_params,
            "security": [{"bearerAuth": []}],
            "requestBody": _request_body(input_schema, required=True),
            "responses": {
                "200": _versioned(_response("Updated", ref_schema)),
                "412": changed,
                **update_extra,
            },
        }

    if Action.DELETE in actions:
        detail_ops["delete"] = {
            "tags": [tag],
            "summary": f"Delete a {model_name}",
            "parameters": write_params,
            "security": [{"bearerAuth": []}],
            "responses": {"204": _response("Deleted"), "412": changed},
        }

    if detail_ops:
        paths[detail_url] = detail_ops

    return paths


# ---------------------------------------------------------------------------
# Auth paths (static)
# ---------------------------------------------------------------------------


def _build_auth_paths() -> dict[str, dict]:
    """Static path definitions for all auth endpoints."""
    tag = "Auth"
    bearer: list[dict[str, Any]] = [{"bearerAuth": []}]
    error_ref = {"$ref": "#/components/schemas/Error"}
    auth_user_ref = {"$ref": "#/components/schemas/AuthUser"}
    auth_user_ext_ref = {"$ref": "#/components/schemas/AuthUserExtended"}

    token_response_schema = _object_schema(
        {
            "token": {"type": "string"},
            "user": auth_user_ref,
            "expires_at": {"type": "string", "format": "date-time"},
        }
    )
    message_schema = _object_schema({"message": {"type": "string"}})

    return {
        "/api/auth/token/": {
            "post": {
                "tags": [tag],
                "summary": "Login — exchange credentials for a Bearer token",
                "requestBody": _request_body(
                    _object_schema(
                        {
                            "username": {"type": "string"},
                            "password": {"type": "string"},
                            "expires_hours": {"type": "integer"},
                            "client": {
                                "type": "string",
                                "maxLength": 60,
                                "description": "This app or device's name: each client keeps its own login "
                                "token. Without it, the user's one default token is rotated.",
                            },
                        },
                        required=["username", "password"],
                    ),
                    required=True,
                ),
                "responses": {
                    "200": _response("Token issued", token_response_schema),
                    "400": _response("Missing fields", error_ref),
                    "401": _response("Invalid credentials", error_ref),
                },
            },
        },
        "/api/auth/token/refresh/": {
            "post": {
                "tags": [tag],
                "summary": "Refresh a login token",
                "security": bearer,
                "requestBody": _request_body(
                    _object_schema({"expires_hours": {"type": "integer"}})
                ),
                "responses": {
                    "200": _response("Token refreshed", token_response_schema),
                },
            },
        },
        "/api/auth/register/": {
            "post": {
                "tags": [tag],
                "summary": "Register a new user",
                "security": bearer,
                "requestBody": _request_body(
                    _object_schema(
                        {
                            "username": {"type": "string"},
                            "password": {"type": "string"},
                            "email": {"type": "string", "format": "email", "nullable": True},
                        },
                        required=["username", "password"],
                    ),
                    required=True,
                ),
                "responses": {
                    "201": _response("User created", token_response_schema),
                    "400": _response("Validation error", error_ref),
                },
            },
        },
        "/api/auth/me/": {
            "get": {
                "tags": [tag],
                "summary": "Get current user profile",
                "security": bearer,
                "responses": {
                    "200": _response("User profile", auth_user_ref),
                },
            },
        },
        "/api/auth/password/": {
            "post": {
                "tags": [tag],
                "summary": "Change own password",
                "security": bearer,
                "requestBody": _request_body(
                    _object_schema(
                        {
                            "current_password": {"type": "string"},
                            "new_password": {"type": "string"},
                        },
                        required=["current_password", "new_password"],
                    ),
                    required=True,
                ),
                "responses": {
                    "200": _response("Password updated", message_schema),
                    "400": _response("Validation error", error_ref),
                },
            },
        },
        "/api/auth/password-requirements/": {
            "get": {
                "tags": [tag],
                "summary": "Get password validation rules",
                "responses": {
                    "200": _response(
                        "Password requirements",
                        _object_schema(
                            {
                                "requirements": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                            }
                        ),
                    ),
                },
            },
        },
        "/api/auth/users/": {
            "get": {
                "tags": [tag],
                "summary": "List and search users",
                "security": bearer,
                "parameters": [
                    {"name": "q", "in": "query", "schema": {"type": "string"}},
                    {"name": "page", "in": "query", "schema": {"type": "integer"}},
                    {"name": "page_size", "in": "query", "schema": {"type": "integer"}},
                    _LIMIT_ALIAS_PARAM,
                    {
                        "name": "ordering",
                        "in": "query",
                        "schema": {"type": "string"},
                        "description": "Order by: username, email, pk",
                    },
                ],
                "responses": {
                    "200": _response(
                        "Paginated user list",
                        _object_schema(
                            {
                                "count": {"type": "integer"},
                                "page": {"type": "integer"},
                                "total_pages": {"type": "integer"},
                                "next": {"type": "string", "nullable": True},
                                "previous": {"type": "string", "nullable": True},
                                "results": {
                                    "type": "array",
                                    "items": auth_user_ext_ref,
                                },
                            }
                        ),
                    ),
                },
            },
        },
        "/api/auth/users/{id}/": {
            "get": {
                "tags": [tag],
                "summary": "Get user detail",
                "security": bearer,
                "parameters": [_ID_PATH_PARAM],
                "responses": {
                    "200": _response("User detail", auth_user_ext_ref),
                    "404": _response("Not found"),
                },
            },
            "patch": {
                "tags": [tag],
                "summary": "Update a user",
                "security": bearer,
                "parameters": [_ID_PATH_PARAM],
                "requestBody": _request_body(
                    _object_schema(
                        {
                            "email": {"type": "string", "format": "email", "nullable": True},
                            "first_name": {"type": "string"},
                            "last_name": {"type": "string"},
                            "is_staff": {"type": "boolean"},
                            "is_active": {"type": "boolean"},
                        }
                    )
                ),
                "responses": {
                    "200": _response("User updated", auth_user_ext_ref),
                    "400": _response("Validation error", error_ref),
                },
            },
        },
        "/api/auth/users/{id}/password/": {
            "post": {
                "tags": [tag],
                "summary": "Set a user's password (admin)",
                "security": bearer,
                "parameters": [_ID_PATH_PARAM],
                "requestBody": _request_body(
                    _object_schema(
                        {"new_password": {"type": "string"}},
                        required=["new_password"],
                    ),
                    required=True,
                ),
                "responses": {
                    "200": _response("Password updated", message_schema),
                    "400": _response("Validation error", error_ref),
                },
            },
        },
        "/api/auth/users/{id}/deactivate/": {
            "post": {
                "tags": [tag],
                "summary": "Deactivate a user and revoke tokens",
                "security": bearer,
                "parameters": [_ID_PATH_PARAM],
                "responses": {
                    "200": _response("User deactivated", message_schema),
                },
            },
        },
        "/api/auth/logout/": {
            "post": {
                "tags": [tag],
                "summary": "Revoke current login token",
                "security": bearer,
                "responses": {
                    "200": _response("Logged out", message_schema),
                },
            },
        },
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _build_custom_paths(custom_registry: list[dict]) -> dict[str, dict]:
    """Turn ``register_api_path`` entries into OpenAPI path objects.

    The base path is resolved by reversing each entry's ``url_name`` (so the
    host's mount prefix is picked up), then ``subpath`` is appended.
    """
    from django.urls import NoReverseMatch, reverse

    paths: dict[str, dict] = {}
    for entry in custom_registry:
        try:
            base = reverse(entry["url_name"])
        except NoReverseMatch:
            continue
        subpath = entry.get("subpath", "")
        path = base.rstrip("/") + "/" + subpath.lstrip("/") if subpath else base

        operations: dict[str, dict] = {}
        for method in entry["methods"]:
            op: dict = {
                "tags": entry["tags"],
                "summary": entry["summary"],
                "parameters": entry["parameters"],
                "responses": entry["responses"],
                "security": [{"bearerAuth": []}],
            }
            if entry.get("request_body") and method not in ("GET", "DELETE"):
                op["requestBody"] = entry["request_body"]
            operations[method.lower()] = op
        paths.setdefault(path, {}).update(operations)
    return paths


def build_openapi_spec(
    api_registry: list[tuple[type[CRUDView], str]],
    server_url: str | None = None,
    custom_paths: list[dict] | None = None,
) -> dict:
    """Build a complete OpenAPI 3.0.3 spec from the SmallStack API registry.

    Parameters
    ----------
    api_registry:
        List of ``(crud_config, list_url_name)`` tuples from ``_api_registry``.
    server_url:
        Optional base URL (e.g. ``http://localhost:8005/``).
    custom_paths:
        Optional list of ``register_api_path`` entries (``_custom_api_registry``)
        for hand-rolled function views that opt into the schema.

    Returns
    -------
    dict
        OpenAPI 3.0.3 specification as a JSON-serialisable dict.
    """
    from django.conf import settings

    spec: dict = {
        "openapi": "3.0.3",
        "info": {
            "title": "SmallStack API",
            # Derived from the package version (settings.SMALLSTACK_VERSION) so the
            # published contract never drifts from the release — same reconciliation
            # applied to MCP_SERVER_VERSION.
            "version": getattr(settings, "SMALLSTACK_VERSION", "0.0.0"),
            "description": "Auto-generated API documentation for SmallStack.",
        },
    }

    if server_url:
        spec["servers"] = [{"url": server_url.rstrip("/")}]

    # Paths
    paths: dict[str, dict] = {}
    schemas: dict[str, dict] = {}

    for crud_config, list_url_name in api_registry:
        if crud_config.model is None:
            continue  # an api-registered CRUDView always has a model, but keep mypy happy
        model_name = crud_config.model.__name__
        crud_paths = _build_crud_paths(crud_config, list_url_name)
        paths.update(crud_paths)
        schemas[model_name] = _build_crud_schema(crud_config)
        schemas[f"{model_name}Input"] = _build_crud_schema(crud_config, write=True)

    # Auth paths
    paths.update(_build_auth_paths())

    # Custom (non-CRUDView) paths registered via register_api_path
    if custom_paths:
        paths.update(_build_custom_paths(custom_paths))

    # Auth schemas
    schemas["AuthUser"] = {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "username": {"type": "string"},
            "email": {"type": "string", "format": "email", "nullable": True},
            "is_staff": {"type": "boolean"},
        },
    }
    schemas["AuthUserExtended"] = {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "username": {"type": "string"},
            "email": {"type": "string", "format": "email", "nullable": True},
            "is_staff": {"type": "boolean"},
            "first_name": {"type": "string"},
            "last_name": {"type": "string"},
            "is_active": {"type": "boolean"},
            "date_joined": {"type": "string", "format": "date-time", "nullable": True},
        },
    }

    # Error schema
    schemas["Error"] = _build_error_schema()

    spec["paths"] = paths
    spec["components"] = {
        "schemas": schemas,
        "securitySchemes": {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "SmallStack API Token",
            },
        },
    }

    return spec
