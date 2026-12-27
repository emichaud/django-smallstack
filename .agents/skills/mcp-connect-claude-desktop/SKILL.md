---
name: mcp-connect-claude-desktop
description: "Connect Claude Desktop / Claude.ai Connectors UI to the server"
license: MIT
metadata:
  source: "docs/skills/mcp/connect-claude-desktop.md"
  section: "MCP (Model Context Protocol)"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/mcp/connect-claude-desktop.md` by `make skills-index` — edit the source, not this file.

# Skill: Connect Claude Desktop to the MCP server

## When to use this skill
The user wants to validate the MCP server from a real client.

## Two paths

### A. Claude Desktop / Claude.ai — Connectors UI (OAuth)

1. Confirm OAuth discovery works:

   ```bash
   curl -s http://localhost:8005/.well-known/oauth-protected-resource | jq .resource
   # → "http://localhost:8005/mcp"   (NO trailing slash)
   curl -s http://localhost:8005/.well-known/oauth-authorization-server | jq .issuer
   # An anonymous initialize must ask for sign-in (that's how Claude detects OAuth):
   curl -si -X POST http://localhost:8005/mcp -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' | grep -iE '^HTTP|www-authenticate'
   # → HTTP/1.1 401 … WWW-Authenticate: Bearer realm="mcp", …, resource_metadata="…/.well-known/oauth-protected-resource"
   ```

2. In Claude Desktop → Settings → Connectors → "Add custom connector":
   - URL: `http://localhost:8005/mcp` (or your prod URL)
   - Name: anything

3. Claude pops a browser window → consent page → Allow → done. To give Claude less than your whole account, choose *Only what these groups allow* there first (missing when you're in no groups); fewer tools in `tools/list` afterwards is that limit working. Claude.ai's callback is `https://claude.ai/…`; Claude Desktop and Claude Code use `claude://claude.ai/mcp-auth-callback/…`, which the server accepts through `MCP_OAUTH_NATIVE_REDIRECT_SCHEMES` (default `claude`). A `400 invalid_request` about `redirect_uri` before the consent page means that setting was changed: see [`debug-mcp-failure.md`](debug-mcp-failure.md) step 3.

4. Sanity check by asking Claude: "What tools do you have from this server?"

### B. Claude Desktop — JSON config (raw Bearer)

1. Mint a token:

   ```bash
   uv run python manage.py create_api_token me --name "claude-desktop" --access-level readonly
   ```

2. Edit `~/Library/Application Support/Claude/claude_desktop_config.json`:

   ```json
   {
     "mcpServers": {
       "smallstack": {
         "command": "npx",
         "args": ["mcp-remote", "https://your-host/mcp"],
         "env": {
           "AUTHORIZATION": "Bearer <paste raw key>"
         }
       }
     }
   }
   ```

3. Restart Claude Desktop. Connector should appear; ask: "List the tools you have."

## Validating end-to-end

```bash
make mcp-test
```

This mints a temporary readonly token, hits the running `/mcp` endpoint with `tools/list` + a sample `tools/call`, then revokes the token. Exits 0 on success, 2 on connection failure, 4 on any JSON-RPC error.

If you need the raw curl form (e.g. inside a one-off script), it's:

```bash
curl -s -X POST http://localhost:8005/mcp \
  -H "Authorization: Bearer <key>" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | jq '.result.tools | length'
```

Should print an integer. Even 0 is success — it means dispatch + auth work; you just don't have any tools registered yet.

## If it fails

`uv run python manage.py mcp_doctor` first. Then `kamal app logs | grep apps.mcp` (or `tail -f` the dev log). See [`mcp-debugging.md`](../../apps/smallstack/docs/mcp-debugging.md) for the symptom → cause table.
