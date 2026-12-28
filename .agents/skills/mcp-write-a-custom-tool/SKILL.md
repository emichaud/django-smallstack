---
name: mcp-write-a-custom-tool
description: "Add cross-cutting tools with the @tool decorator + current_context()"
license: MIT
metadata:
  source: "docs/skills/mcp/write-a-custom-tool.md"
  section: "MCP (Model Context Protocol)"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/mcp/write-a-custom-tool.md` by `make skills-index` — edit the source, not this file.

# Skill: Write a custom MCP tool

## When to use this skill
The user wants a tool that doesn't fit "list/get/create/update/delete one model" — usually an aggregate (`summary_`, `count_`), a cross-model lookup (`find_anything`), or a side-effect (`send_invoice`).

## Steps

1. Put the tool in the app that owns the data: `apps/<app>/mcp_tools.py` (here `apps/tickets/mcp_tools.py`).
   The MCP app imports every installed app's `mcp_tools.py` at startup (`MCP_AUTODISCOVER`, on by default),
   so the module needs no registration: the app being in `INSTALLED_APPS` is enough.

2. Define the tool:

   ```python
   # apps/tickets/mcp_tools.py
   from typing import Any

   from apps.mcp.server import current_context, tool
   from apps.tickets.models import Ticket


   @tool(
       "ticket_summary",
       "Counts of tickets by status for the current user. Use this instead of list_tickets when only counts matter.",
       input_schema={"type": "object", "properties": {}, "additionalProperties": False},
   )
   def ticket_summary(args: dict[str, Any]) -> dict[str, int]:
       user = current_context().user
       qs = Ticket.objects.filter(owner=user)
       return {
           "open": qs.filter(status="open").count(),
           "pending": qs.filter(status="pending").count(),
           "closed": qs.filter(status="closed").count(),
       }
   ```

3. Restart the dev server (tools register once, at startup) and check the tool is there:

   ```bash
   uv run python manage.py mcp_doctor --explain ticket_summary   # its description + input_schema
   ```

   A client sees it in `tools/list` (`make mcp-test` with the server up exercises the endpoint).
   If `--explain` says the tool isn't registered, the app is missing from `INSTALLED_APPS`, the file
   isn't named `mcp_tools.py`, or the import failed: `mcp_doctor`'s log shows the traceback.

**A module that isn't an app's `mcp_tools.py`** (cross-cutting tools in a plain package, say
`apps/mcp_tools/summary.py`, or tools from a library) is imported by listing its dotted path in
`MCP_TOOL_MODULES`; with `MCP_AUTODISCOVER = False` this is also how each app's tools get in:

```python
# config/settings/smallstack.py
MCP_TOOL_MODULES = ["apps.mcp_tools.summary"]
```

## Conventions

- `name`: snake_case, verb-noun (`list_`, `summary_`, `find_`, `recent_`, `count_`, `send_`).
- `description`: one sentence, written for the LLM. Tell it *when* to call this tool over alternatives.
- `input_schema`: JSON Schema object. Always set `additionalProperties: False` so the LLM doesn't make up params.
  The server then refuses an argument the schema doesn't name (`invalid_argument`, listing what the tool takes);
  `@tool(..., unknown_argument_hint=fn)` adds advice to that refusal, `fn(unknown_names) -> str` (`""` for none):
  a dataset tool says how its primary key filters.
  Each argument is also checked against its property's `type` before the tool runs: a number for a `string`, a
  word for an `integer`, or `arguments` that isn't an object is refused `invalid_argument` naming the argument.
  An `integer` or `number` may come as a numeric string (`"42"`), and `null` passes as "not given", so convert
  and default as before; `enum`, `maxLength` and the like are still the tool's to check. A handler that
  also reads a string form (a JSON object as text, keys separated by commas) declares it:
  `"type": ["object", "string", "null"]`. A generated tool does this for a list field whose form field
  reads one string (`CalendarKeysField`).
- Return JSON-serializable Python (dict, list, str, int, bool, None, datetime — the dispatcher stringifies datetime via `json.dumps(default=str)`).

## Write tools

```python
@tool("send_invoice", "Email the invoice to the customer for the given pk.", write=True)
def send_invoice(args):
    ...
```

`write=True` ⇒ readonly tokens rejected.

**Annotations.** tools/list sends each tool's MCP `annotations`, the hints a host uses to auto-approve
a call or ask first (`server.tool_annotations`). A tool without `write=True` is `readOnlyHint: true`,
so leave `write` off only for a tool that changes nothing. A write tool is `readOnlyHint: false` and
`destructiveHint: true` unless it says otherwise: `@tool(..., write=True, annotations={"destructiveHint":
False})` for one that only adds, `"idempotentHint": True` for one a repeat call changes nothing more
(`"openWorldHint"` and `"title"` pass through too). `readOnlyHint` always follows `write`. The
generated tools say it themselves: `create_*` isn't destructive, `delete_*` is destructive and
idempotent, `update_*` is destructive.

## Access gating beyond write/read

```python
@tool("manage_users", "Suspend a user.", requires_access="auth")
def manage_users(args):
    ...
```

Order: `readonly` < `staff` < `auth`. A token below the required level gets 403.

## Structured results + `outputSchema`

Every dict a tool returns goes out twice: as the JSON text block (what the model
and older clients read) and as `structuredContent` (what a client or an MCP App
reads fields from). Declare the success shape and it is also sent as the tool's
`outputSchema`. **Declare it as a `TypedDict` return annotation**: `@tool`
derives the schema from it (`apps/mcp/typed_output.py`), and mypy checks the
handler body against the same declaration, so the two cannot drift.

```python
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from apps.mcp.server import ToolError, current_context, tool, tool_error


class InvoiceTotal(TypedDict):
    """One invoice's total."""

    id: int
    status: Literal["draft", "sent", "paid"]
    total: Annotated[str, "Amount due, as a decimal string."]
    paid_at: NotRequired[str | None]  # absent until it is paid
    extra: Any  # varies per customer: leave it open


@tool("invoice_total", "Total of one invoice.", {...input schema...})
def invoice_total(args: dict[str, Any]) -> InvoiceTotal | ToolError:
    invoice = Invoice.objects.filter(pk=args["id"]).first()
    if invoice is None:
        return tool_error("not_found", f"No invoice {args['id']}.")
    return {"id": invoice.pk, "status": invoice.status, "total": str(invoice.total), "extra": invoice.extra}
```

**Refuse with `tool_error(code, message)`**: every tool, generated and
hand-written, answers a refusal as `{"error": {"code", "message", "fields"?}}`,
so an agent branches on `code` instead of parsing prose. The codes are a closed
vocabulary (`apps.mcp.server.REFUSAL_CODES`); add one only deliberately, there
and here. The general ones, for any tool: `invalid_argument` · `not_found` ·
`not_permitted` · `validation_error` (with `fields`) · `conflict` · `unsupported` ·
`rate_limited` (sent by the server, not by tools: the token's API rate limit,
before the tool runs; `retry_after` is the seconds to wait, also in the
`Retry-After` header).
A tool that still returns `{"error": "<sentence>"}` has it put in the object by the
dispatcher (code `invalid_argument`, a warning logged): use `tool_error`. A failure the
server answers as a JSON-RPC error (an unknown tool or method, a token that can't call the
tool, a tool that raised) carries the same `{code, message}` object as `error.data`, so
`code` is one string vocabulary on every road, and REST's error bodies use it too.
The approval tools (`request_approval`, `decide_approval`,
`access_request_membership`) name a few outcomes an agent acts on differently:
`not_eligible` (you can't decide this one; ask someone who can) ·
`too_many_pending` (wait for your open requests) · `disabled` (approvals are off
on this site) · `unknown_kind` · `bad_target` · `bad_assignees` ·
`bad_permission` (an argument names nothing usable) · `reason_required` ·
`directory_managed` (the group follows a directory: change it there) ·
`unchanged` (already as asked; nothing to approve).
A lookup that raises `Http404` / `DoesNotExist` out of a tool is answered
`not_found`, `PermissionDenied` `not_permitted`, and Django's `ValidationError`
(a value the database can't take, such as an id that isn't a UUID)
`invalid_argument`, by the dispatcher.
Use the same message text a person would read; `fields` carries per-field detail.

Clients **validate** `structuredContent` against `outputSchema` and throw on a
mismatch, so a schema that is wrong in any success case breaks the tool. Type
what your handler fixes; make a sometimes-absent key `NotRequired`; leave a value
whose type a hook, a downstream app or user data decides as `Any`. Extra keys
are allowed. `ToolError` members of the union are left out of the schema: a
refusal is sent as text only, never checked against it.

Pass `output_schema={...}` (root `"type": "object"`) instead when the shape is
open by contract, so a TypedDict would only be casts: the search tools
(`apps/search/mcp_tools.py`) share one, because a view's `transform_hit` can
put anything in a hit. An explicit `output_schema` wins over the annotation.

**Prove it.** Test settings set `MCP_VALIDATE_OUTPUT_SCHEMAS = True`: every call
to a schema'd handler is checked and a mismatch raises `OutputSchemaMismatch`.
That proves only the tools a test calls, so give each one a test that calls it
with a success result, then run `pytest --mcp-schema-coverage` on the full suite:
it lists every schema'd tool no test reached. References: `apps/approvals/mcp_tools.py`
(TypedDicts) and `apps/mcp/factory.py` (the generated CRUD tools).

## Resources

To let a client list and read documents (a user can attach one to a
conversation), register a provider: an object with
`list_resources(user) -> Iterable[Resource]` and
`read_resource(uri, user) -> ResourceContents | None`, both from
`apps.mcp.server`, via `register_resource_provider("name", provider)` in your
app's `mcp_tools.py`. The provider decides access: list only what `user` may
read, and return `None` from `read_resource` for anything else (the client gets
"not found", existence-hidden). Read only URIs your listing offers, never build
a file path from one. `apps/help/mcp_tools.py` (the help pages as
`smallstack://help/...`) is the reference. resources/list never fails: no token,
an empty list.

An interactive view a host renders for a tool's result (MCP Apps) is a resource
too: `register_ui_resource(...)` plus `meta=ui_meta(uri)` on the tool; see
`review_approvals` in `apps/approvals/mcp_tools.py`.

## Sync by default

Write a plain `def` and call the ORM directly. Every bundled tool does. `/mcp` is served by a WSGI thread that waits for your handler to finish, so `async def` buys no concurrency: the request costs the same thread either way.

`async def` is still accepted, for a tool that genuinely awaits external I/O. The dispatcher runs it through `async_to_sync`, so wrap any ORM call in `sync_to_async` (keep the default `thread_sensitive=True`) and it lands on the request's own thread and connection. Never drive a handler with `asyncio.run` — in a test or anywhere else — because that sends the ORM work to a shared background thread outside the request's transaction. `test_async_dispatch_thread.py` pins this.

## Don't

- Don't return querysets — `json.dumps` can't serialize them. Use `list(qs)` + serialize per-item.
- Don't read `request` for identity — use `current_context().user` / `current_context().token`. `current_context().request` is there only to build absolute links back to the site (`apps.mcp.oauth.absolute_url`); it is `None` outside the HTTP view.
- Don't bypass `get_list_queryset` if you can call it. Tenancy is one of the things that makes MCP safe.
