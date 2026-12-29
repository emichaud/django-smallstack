"""Real REST responses validate against the OpenAPI schema the server publishes (REF26).

The schema said a dashboard's ``owner`` was an integer while every response
carried ``{"id", "name"}`` (the view expands it), a property like ``sharing``
was a "string" while it is an object, a NULL column wasn't ``nullable``, and a
list row (which carries only the list columns) broke the write form's
``required``. A generated client trusted the schema and failed on the first
read. This walks every CRUD list and detail GET with rows in it, and every
registered custom GET with no path parameter, and validates the JSON body
against the operation's documented 200 schema.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client

jsonschema = pytest.importorskip("jsonschema")

pytestmark = pytest.mark.django_db


def _to_json_schema(node):
    """OpenAPI 3.0 → JSON Schema 2020-12: ``nullable`` becomes a null type."""
    if isinstance(node, list):
        return [_to_json_schema(n) for n in node]
    if not isinstance(node, dict):
        return node
    out = {k: _to_json_schema(v) for k, v in node.items()}
    if out.pop("nullable", False) and "type" in out:
        out["type"] = [out["type"], "null"]
    if "$ref" in out:
        out["$ref"] = out["$ref"].replace("#/components/schemas/", "#/$defs/")
    return out


def _ok_schema(op):
    return (op.get("responses", {}).get("200", {}).get("content", {}).get("application/json", {}).get("schema"))


@pytest.fixture
def seeded_client():
    from apps.dashboards.models import Dashboard, Metric, Report

    admin = get_user_model().objects.create_superuser("schema-admin", "a@example.com", "p")
    call_command("seed_dashboards", verbosity=0)
    for model in (Metric, Dashboard, Report):
        model.objects.update(owner=admin, created_by=admin)  # owner/created_by expanded as objects
    client = Client()
    client.force_login(admin)
    return client


def _problems(client, path, schema, defs):
    response = client.get(path, HTTP_ACCEPT="application/json")
    if response.status_code != 200 or "json" not in response.get("Content-Type", ""):
        return None, []
    body = response.json()
    full = {**_to_json_schema(schema), "$defs": defs}
    errors = jsonschema.Draft202012Validator(full).iter_errors(body)
    return body, [f"{path} {'/'.join(map(str, e.absolute_path))}: {e.message[:160]}" for e in errors]


def test_every_get_response_matches_its_published_schema(seeded_client):
    spec = seeded_client.get("/api/schema/openapi.json").json()
    defs = _to_json_schema(spec["components"]["schemas"])
    problems: list[str] = []
    checked_rows = 0
    for path, ops in spec["paths"].items():
        if "get" not in ops or not _ok_schema(ops["get"]):
            continue
        if "{" in path:
            continue
        body, found = _problems(seeded_client, path, _ok_schema(ops["get"]), defs)
        problems += found
        detail = path.rstrip("/") + "/{id}/"
        rows = (body or {}).get("results") if isinstance(body, dict) else None
        if rows and detail in spec["paths"] and _ok_schema(spec["paths"][detail].get("get", {})):
            checked_rows += 1
            one = detail.replace("{id}", str(rows[0]["id"]))
            _, found = _problems(seeded_client, one, _ok_schema(spec["paths"][detail]["get"]), defs)
            problems += found
    assert checked_rows >= 3, "too few CRUD endpoints had rows to check"
    assert not problems, "responses that break the published schema:\n" + "\n".join(problems)


def test_owner_is_documented_as_the_object_responses_carry(seeded_client):
    spec = seeded_client.get("/api/schema/openapi.json").json()
    board = spec["components"]["schemas"]["Dashboard"]["properties"]
    assert board["owner"]["type"] == "object" and set(board["owner"]["properties"]) == {"id", "name"}
    # A write is described by its own schema (the form's fields and required ones).
    post = spec["paths"]["/smallstack/api/dashboards/boards/"]["post"]
    assert post["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/DashboardInput")
    assert "owner" not in spec["components"]["schemas"]["DashboardInput"]["properties"]
    row = seeded_client.get("/smallstack/api/dashboards/boards/").json()["results"][0]
    assert set(row["owner"]) == {"id", "name"}
