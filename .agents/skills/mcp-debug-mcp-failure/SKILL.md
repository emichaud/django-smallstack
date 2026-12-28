---
name: mcp-debug-mcp-failure
description: "Decision tree for diagnosing connector failures"
license: MIT
metadata:
  source: "docs/skills/mcp/debug-mcp-failure.md"
  section: "MCP (Model Context Protocol)"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/mcp/debug-mcp-failure.md` by `make skills-index` — edit the source, not this file.

# Skill: Debug an MCP failure

## When to use this skill
A client (Claude Desktop, Claude.ai, custom) is failing to attach to `/mcp` or a tool call is erroring.

## Decision tree

0. **Prefer clicking?** If `/smallstack/mcp/` resolves on this project, every check below has a browser surface — Health page mirrors `mcp_doctor`, Tools page mirrors `--explain`, Activity page filters request history. See [`mcp-admin-pages.md`](mcp-admin-pages.md) for the page → answer mapping.

1. **No tools showing up at all** → `mcp_doctor`. If the registry shows 0 tools, no CRUDView has `enable_mcp = True` and `MCP_TOOL_MODULES` is empty. If the doctor WARNs that `enable_mcp = True` files aren't represented in the registry, the named file's CRUDView isn't being imported — either `MCP_AUTODISCOVER` is off, or the CRUDView lives outside `views.py`/`mcp_tools.py` and the owning app's `AppConfig.ready()` isn't importing it.

   **The LLM sees the wrong tool list or wrong schema?** → `mcp_doctor --explain` dumps every registered tool's description + `inputSchema`. Use `--explain TOOL_NAME` for one tool; pipe `--explain --json` through `jq` for surgical queries like "which tools take a `status` parameter?". Typical findings:
   - Schema is missing a filter the user expects → add the field to `filter_fields` on the CRUDView.
   - Description is the bare model name → set `mcp_description` to a sentence the LLM can match against.
   - Read tool incorrectly marked `write: True` (or vice-versa) → check the decorator / `Action` mapping.

   **Doctor passes but real HTTP calls fail?** → `make mcp-test` runs the same mint → tools/list → tools/call → revoke loop against a live server (not the in-process test client). Catches reverse-proxy bugs, port collisions, header-stripping middleware, and CSP changes that wouldn't show up in the doctor's in-process self-test. Exits 2 on connection failure, 4 on JSON-RPC error.

2. **Client says "couldn't connect", no log lines** → the GET banner is reachable, but POST isn't. Three usual causes:
   - APPEND_SLASH redirected POST to GET. Both `/mcp` and `/mcp/` must accept POST. Check `apps/mcp/urls.py` — it should mount the same view twice.
   - Bad `protocolVersion` on `initialize`. Check `MCP_SUPPORTED_PROTOCOL_VERSIONS` is populated; the dispatcher echoes the client's value if supported, else falls back to the first entry.
   - 401 missing `WWW-Authenticate`. Every 401 must include `Bearer realm="mcp", resource_metadata="…"` (with `error="invalid_token"` when a token was sent and refused; none when no token was sent).

   **Claude Desktop shows "No sign-in" when adding the connector, then fails** → `initialize` answered 200 without a token, so the client never looked for OAuth. `MCP_INITIALIZE_REQUIRES_AUTH` (default on) makes it 401 with the `WWW-Authenticate` pointer; check it isn't set `False`, and that no proxy strips the header. Log line: `MCP AUTH initialize needs sign-in reason=missing_bearer`.

3. **Connecting fails before the consent page: `400 invalid_request`, "redirect_uri must be https, http on a loopback host, or an app scheme this server allows"** → the client's OAuth callback uses a scheme the server doesn't accept. The log line `OAUTH AUTHORIZE reject reason=redirect_uri scheme=<scheme>` names it. Claude Desktop and Claude Code use `claude://`, allowed by default; another native client needs its scheme added to `MCP_OAUTH_NATIVE_REDIRECT_SCHEMES` (`claude,cursor`). The same 400 comes back for a `redirect_uri` with `user@` in it, a `#fragment`, or a space or control character, whatever the scheme. If the scheme is listed and still refused, run `manage.py check`: `mcp_server.W001` names entries that are ignored (`http`/`https` can't be listed, nor `javascript`, `file` or a one-letter scheme).

4. **OAuth consent page hangs after Allow** → site-wide CSP `form-action 'self'` blocks the cross-origin redirect to Claude.ai's callback. `_add_csp_for_redirect` in `apps/mcp/oauth_views.py` (called from `AuthorizeView`) already overrides this per-response, with `form-action 'self' <scheme>://<host[:port]>` of the validated `redirect_uri` — verify no upstream middleware is restoring the stricter header.

5. **`tools/call` returns -32603 with traceback** → check `apps.mcp.views` ERROR lines. Most often: tool tried to read from `request` (use `current_context()`) or returned a non-JSON-serializable value (call `list(qs)` or serialize manually). Bad arguments never get here: a wrong-typed or unknown argument, a lookup that finds nothing, or a value the database can't take comes back as a refusal in the result.

6. **`tools/call` returns 403 / "Forbidden: readonly_blocked"** → the tool is `write=True` and the token is readonly. Mint a staff token or remove `write=True` if the tool is actually read-only.

7. **`tools/call` returns "Forbidden: staff_required"** → CRUDView has `StaffRequiredMixin` and `token.user.is_staff` is False. Wrong user, or token belongs to a non-staff user.

8. **`issuer_url` advertises `http://` behind kamal-proxy** → `request.is_secure()` returns False inside the WSGI worker; the proxy isn't forwarding `X-Forwarded-Proto`. Check kamal config.

## Log patterns to grep for

```bash
kamal app logs | grep -E "apps\.mcp\.(views|oauth_views|auth|factory)"
```

- `MCP REQ method=…` — request arrived
- `MCP RESP method=… status=… duration_ms=…` — request finished
- `MCP AUTH failed reason=…` — bearer-related rejection
- `MCP AUTH initialize needs sign-in reason=…` — the expected first answer to a client that hasn't signed in yet (not an error)
- `MCP TOOL deny tool=… reason=…` — access check rejected a call
- `MCP TOOL exception tool=…` — handler raised; traceback follows
- `OAUTH AUTHORIZE reject reason=redirect_uri scheme=…` — the client's callback scheme isn't allowed (see 3)
- `OAUTH TOKEN reject reason=pkce_mismatch` — PKCE verification failed (wrong verifier or stale code)

## Enable verbose logging when stuck

```bash
MCP_VERBOSE_LOGGING=true uv run python manage.py runserver 8005
```

DEBUG-level lines include truncated request/response bodies.

## Don't

- Don't "fix" 401 on session-only requests. MCP is bearer-only by design.
- Don't add the request body to logs at INFO. The verbose mode exists for a reason — bodies can contain user data.
