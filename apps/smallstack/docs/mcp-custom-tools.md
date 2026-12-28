# Writing custom MCP tools

The factory covers CRUD. For aggregation, summary, or cross-cutting lookups, use the `@tool` decorator. These are exactly the "composability" wins for LLM chat — one tool call replaces N CRUD round-trips.

## Skeleton

Put the tool in the app that owns the data, in a module named `mcp_tools.py`.
The MCP app imports every installed app's `mcp_tools.py` at startup
(`MCP_AUTODISCOVER`, on by default), and the `@tool` decorator self-registers:
nothing to list in settings.

```python
# apps/tickets/mcp_tools.py
from typing import Any

from apps.mcp.server import current_context, tool
from apps.tickets.models import Ticket


@tool(
    "ticket_summary",
    "Counts of tickets by status for the current user — use this instead of list_tickets when only counts matter.",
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

Restart the server, then `uv run python manage.py mcp_doctor --explain ticket_summary`
shows it. A module that fails to import is logged (`autodiscover failed to import …`) with its
traceback, and its tools are simply absent.

## Modules outside an app's `mcp_tools.py`

Cross-cutting tools in a plain package (`apps/mcp_tools/summary.py`), or with
`MCP_AUTODISCOVER = False`, are imported by listing the module:

```python
# config/settings/smallstack.py
MCP_TOOL_MODULES = ["apps.mcp_tools.summary"]
```

`AppConfig.ready()` imports each entry at startup, the `@tool` decorator self-registers.

## Sync by default

Write a plain `def` and call the ORM directly. Every bundled tool does. `/mcp` is served by a WSGI thread that waits for your handler to finish, so `async def` buys no concurrency: the request costs the same thread either way.

`async def` is still accepted, for a tool that genuinely awaits external I/O. The dispatcher runs it through `async_to_sync`, so wrap any ORM call in `sync_to_async` (keep the default `thread_sensitive=True`) and it lands on the request's own thread and connection. Never drive a handler with `asyncio.run` — in a test or anywhere else — because that sends the ORM work to a shared background thread outside the request's transaction. `test_async_dispatch_thread.py` pins this.

## Write tools

```python
@tool("send_invoice", "Email the invoice to the customer.", write=True)
def send_invoice(args):
    ...
```

`write=True` rejects readonly tokens. The reverse — gating a tool to `auth`-level only — uses `requires_access="auth"`.

## Reading the user

`current_context()` raises `LookupError` outside a dispatch, so tool callbacks can safely assume a `ToolContext` is set. Both `user` and `token` are attached.

## Naming

- snake_case
- verb-noun: `list_`, `get_`, `summary_`, `find_`, `recent_`, `count_`
- Prefer a stable name over a "smart" one — LLMs key off the exact string

## Return convention

Plain JSON-serializable Python (`dict`, `list`, `str`, `int`, `bool`, `None`). Datetimes are stringified by the dispatcher; QuerySets are not — call `list(qs)` and serialize per-item if you want one.
