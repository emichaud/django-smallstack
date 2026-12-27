# MCP authentication

MCP requires a Bearer token. Session cookies are deliberately rejected — the protocol is bearer-only.

## Two ways to mint a token

### Manual (curl, scripts, CI)

```bash
uv run python manage.py create_api_token \
  --user alice \
  --name "CI runner" \
  --access-level readonly
```

`--access-level` is one of `readonly` / `staff` / `auth`. Raw key is printed once.

### OAuth (Claude Desktop / Claude.ai Connectors UI)

Fully automatic. The flow:

1. Client calls `POST /mcp/oauth/register` (RFC 7591 DCR) → gets a `mcp_…` client_id
2. Client redirects user to `GET /mcp/oauth/authorize?client_id=…&redirect_uri=…&code_challenge=…&code_challenge_method=S256&state=…`
3. User signs in (Django session) → consent page (`apps/mcp/templates/mcp/authorize.html`), where they may choose *Only what these groups allow*
4. User clicks Allow → server mints `APIToken(name="MCP — <client_id>")` (`staff` when a staff user approves the `write` scope, otherwise `readonly`; limited to the groups chosen, if any), writes a one-shot `OAuthAuthorizationCode` row, 302s back with `?code=…&state=…`
5. Client calls `POST /mcp/oauth/token` with the code + PKCE verifier → gets the bearer

The group choice shows only to people with groups to choose from: their own, or every group for a superuser. A limited connection lists and runs only the tools its groups allow; see [`api-tokens.md`](api-tokens.md#limiting-a-token-to-groups). A form posted without the choice means everything; one that names groups without choosing the limit is refused.

PKCE is S256-only. `plain` is rejected.

The `redirect_uri` in step 2 must be one of:

- `https` on any host (Claude.ai's callback);
- `http` on a loopback host (`127.0.0.1`, `::1`, `localhost`): CLI and desktop clients running a local listener;
- a native-app scheme listed in `MCP_OAUTH_NATIVE_REDIRECT_SCHEMES` (default `claude`: Claude Desktop and Claude Code use `claude://claude.ai/mcp-auth-callback/...`).

Anything else is a `400 invalid_request` before the consent page, logged as `OAUTH AUTHORIZE reject reason=redirect_uri scheme=<scheme>`. Registration is stateless, so this rule, PKCE and the destination shown on the consent page are what stop a poisoned `redirect_uri`. See [`mcp-settings.md`](mcp-settings.md#mcp_oauth_native_redirect_schemes).

## Access levels

| Level | Read tools | Write tools | Staff-mixin tools |
|---|---|---|---|
| `readonly` | yes | **no** | no |
| `staff` | yes | yes | yes if user `is_staff` |
| `auth` | yes | yes | yes if user `is_staff` |

`write=True` on a `@tool` (or any factory-emitted create/update/delete) rejects `readonly` tokens with RPC -32600 / HTTP 403.

## Token management

Two surfaces:

- **`/smallstack/tokens/`** — self-service. Any authenticated user can list, mint (read-only), view, and revoke their own tokens. Staff holding `smallstack.view_apitoken` (the *Token manager* group) see all tokens. This is where the OAuth consent page sends users for post-grant management. See [`api-tokens.md`](api-tokens.md).
- **`/explorer/auth/apitoken/`** — staff-only (via `APITokenAdmin.explorer_enabled = True`). Cross-user audit and bulk actions.

OAuth-minted tokens (from the Claude.ai Connectors UI flow) show up immediately in both places. A user can revoke "their" Claude.ai token from `/smallstack/tokens/` without needing staff escalation — closing the UX gap that existed before tokenmgr landed.

## RFC discovery

- `/.well-known/oauth-authorization-server` — RFC 8414
- `/.well-known/oauth-protected-resource` — RFC 9728 (`resource` deliberately has no trailing slash to match Claude.ai's literal comparison)
- `/mcp/oauth/register` — RFC 7591 (stateless; PKCE binds everything at /authorize)
- `/mcp/oauth/revoke` — RFC 7009 (soft-revoke; 200 even for unknown tokens to avoid enumeration)

## 401 + WWW-Authenticate

`POST /mcp` without a Bearer returns HTTP 401 with:

```
WWW-Authenticate: Bearer realm="mcp", error="invalid_token", resource_metadata="https://host/.well-known/oauth-protected-resource"
```

Per RFC 9728. Stale-token clients use this to discover where to start re-auth.
