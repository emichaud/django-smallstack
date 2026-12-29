# API tokens — self-service management

SmallStack ships a token management UI at **`/smallstack/tokens/`**. Any authenticated user can list, mint, view, and revoke their own API tokens. Seeing every account's tokens needs a staff account holding `smallstack.view_apitoken` (the *Token manager* group); other staff see their own, as everyone does. Revoking someone else's needs `smallstack.change_apitoken` (the *Token manager* group), and only a superuser revokes a superuser's. The page sits in the sidebar as **API Tokens** next to MCP and Backups.

This complements the existing surfaces:

| Surface | Audience | Purpose |
|---|---|---|
| `/smallstack/tokens/` | Any authenticated user (this page) | Self-service mint / view / revoke for your own tokens |
| `/explorer/auth/apitoken/` | Staff only | Cross-user audit / bulk operations |
| Django admin `/admin/smallstack/apitoken/` | Superusers | Schema-level edits |
| `manage.py create_api_token` | CLI / scripts | Scripted mint (e.g. CI) |
| `POST /api/auth/token/` | Programmatic | Mint via REST (basic-auth → token) |
| `POST /mcp/oauth/token` | OAuth clients | OAuth-minted tokens (Claude Desktop / Connectors UI) |

All surfaces store into the same `APIToken` model. A token minted by any path can be managed from any other.

## Permissions

| Role | List | Mint | Revoke |
|---|---|---|---|
| Anonymous | redirect to login | — | — |
| Authenticated (non-staff) | own tokens only | own user, `readonly` access level only | own tokens only |
| Staff | own tokens; all with `view_apitoken` | self, or (with `add_apitoken`) a narrower account; `readonly` or `staff` levels | own; others' with `change_apitoken` |
| Superuser | all tokens | self or other; any access level (`auth`/`staff`/`readonly`) | any token |

Non-staff users see a hidden user picker pre-filled with themselves, and only `readonly` in the access-level dropdown. Staff users see the full picker and `readonly` + `staff`. Superusers additionally see `auth`.

## The reveal flow

A raw token key is generated at mint time and immediately hashed for storage. The raw key is **never persisted** — only its SHA-256 hash and an 8-character prefix.

To make the key usable, the mint flow:

1. Creates the row + hash on POST to `/smallstack/tokens/create/`.
2. Stashes the raw key in `request.session` under a one-shot key.
3. Redirects to `/smallstack/tokens/<pk>/reveal/`.
4. Reveal page reads the session, displays the key with a Copy button, and **pops** the session entry so a refresh sees `None`.
5. Refreshing reveal after the pop redirects to the list with a "key is no longer available" message.

If a user navigates away from the reveal page without copying, the key is gone. They have to mint a new token. This is intentional — short-circuiting the one-shot pattern would let attackers replay reveal URLs.

## Stats panel

Each token's detail page (`/smallstack/tokens/<pk>/`) shows a 24-hour usage breakdown when `apps.activity` is installed: total requests, average response time, and per-status-code counts. The numbers come from `RequestLog.objects.filter(api_token=token, timestamp__gte=...)`.

If `apps.activity` isn't installed, the panel shows zeros and a graceful note rather than crashing.

## Dashboard widget

`/smallstack/` shows an **API Tokens** card with:

- `N active` headline
- `of M total (K revoked)` detail
- `operational` status — drives the headline color

The widget is cheap (two COUNT queries) so it doesn't slow the dashboard. The companion `/api/dashboard/widgets/` JSON endpoint includes structured extras: `total_tokens`, `active_tokens`, `revoked_tokens`, `by_access_level: {readonly, staff, auth}`.

## MCP integration

The OAuth consent page at `/mcp/oauth/authorize` deep-links to `/smallstack/tokens/` for post-grant management. When a user signs in to Claude Desktop and clicks Allow, the resulting token shows up here within 1 second of the OAuth dance completing. They can revoke it from this UI any time.

If a downstream project doesn't install `apps.tokenmgr`, MCP falls back to `/explorer/auth/apitoken/` (staff-only). The consent page link still resolves; only the audience is narrower.

## Limiting a token to groups

By default a token can do everything its owner can. Choose **Only what these groups allow** when minting and it holds only what those groups grant:

> the groups' permissions ∩ what the owner may do right now, minus writes if the token is read-only

- You pick from the groups the token's owner is in. A superuser's own token may carry any group.
- It follows the groups: remove a permission from a group, or the owner from the group, and the token loses it on its next request. Delete its last group and it can do nothing.
- A superuser's limited token isn't a superuser.
- The owner still has to be staff for staff endpoints; a group never lets a token in further than its owner.
- The groups are fixed when the token is made. To change them, mint another and revoke this one.
- `auth`-level tokens can't be limited.
- The User model must include `TokenLimitedUserMixin` (SmallStack's does; a project with its own adds it as the first base). Without it minting a limited token is refused, the token page offers no groups, and `manage.py check` warns `smallstack.W005`.
- Connecting Claude Desktop or Claude.ai offers the same choice on the consent page, starting at *Everything you can do*. It is asked on every connection, so choose again when you reconnect; to change it, connect again and revoke the old token.

Being staff opens a lot in SmallStack that asks for no permission, so a limited token is refused wherever nothing asks for one:

| Surface | A limited token |
|---|---|
| CRUDView REST routes, and their MCP tools | needs the model's `view` / `add` / `change` / `delete` permission, whether or not the view sets `model_permissions`. REST refuses with "This token's groups don't grant `app.codename`"; MCP doesn't list the tool, and a call to it anyway answers `-32600` `Forbidden: permission_required`. A read-only token can't use staff MCP tools, limited or not |
| The other bundled MCP tools and REST endpoints | needs the permission for the job: `blog_draft_post` asks for `add` on posts, `blog_publish_post` for `change`, `runbook_delete_document` for `delete` on documents |
| Your own `@api_view`, `@tool` | needs the `permission=` or `limited_gate=` it declares; refused (`token_limited`) when there is neither |
| Help search | any limited token whose groups grant something |
| Feeds, MCP resources, `/api/auth/`, dashboard widgets | refused |
| The API schema (`/api/schema/`, `/api/schema/openapi.json`) | answered, as to anyone: it is public and lists endpoints, not data |

A REST refusal says it is the token: `403` with `"code": "permission_denied"` and "This token's groups don't grant `app.codename`", or `"code": "token_limited"` where nothing names a permission. MCP decides before a tool runs: a tool the token's groups don't allow isn't in `tools/list`, and calling it anyway gets JSON-RPC `-32600` `Forbidden: permission_required` (or `Forbidden: token_limited` where the tool names no permission), which doesn't name the permission; the token's page lists what it holds. Access changes made through a limited token (an approved membership request, say, over REST or MCP `decide_approval`) name the permission the token's groups don't grant, not the account.

One permission doesn't open another model's data. *Dashboard viewer* opens a dashboard, but a card's number also needs `view` on the model its dataset reads; without it the card says it is restricted. Search returns only models the token may view, and an approval request can point only at a row it may view.

### Groups made for tokens

`migrate` creates these beside the Access groups. A token can carry several, so combine them rather than widening one.

| Group | A token limited to it |
|---|---|
| Blog writer | drafts posts, publishes nothing |
| Blog publisher | drafts, edits, publishes and unpublishes posts |
| Runbook reader / Runbook editor | reads documents / also writes and moves them, deletes none |
| Dashboard viewer / Dashboard builder | reads dashboards, metrics, goal lists and reports / also builds them, deletes none |
| Metric recorder | records values of hand-entered metrics its owner may edit: ones the owner owns, and shared ones (no owner) only when the owner is staff |
| Webhook operator | watches, tests and replays deliveries; changes no endpoint |
| Event editor | adds and changes calendar events |
| Approval requester | files approval requests and follows them; decides none (that is *Approver*) |

Publishing a runbook document to a blog takes *Blog publisher* and *Runbook reader*. The runbook write tools, webhook tools and other staff tools still need a `staff` token owned by a staff account.

The Access pages show the limits: a review and the evidence pack name each token's groups, and the *Staff API tokens not limited to groups* finding lists the ones to replace.

For how to open your own endpoint or tool to one, see `docs/skills/access-control.md`.

## CLI minting

`manage.py create_api_token` stays the canonical scripted path:

```bash
uv run python manage.py create_api_token alice --name "CI" --access-level readonly
uv run python manage.py create_api_token alice --name "Blog agent" --group "Blog writer"
```

The web UI is for interactive use; the CLI is for `Makefile` / cron / deploy scripts. Both share the same `APIToken.create_token` factory.

## Related

- [`mcp-auth.md`](mcp-auth.md) — APIToken lifecycle in the MCP context
- [`mcp-admin.md`](mcp-admin.md) — `/smallstack/mcp/` admin pages
- [`authentication.md`](authentication.md) — broader auth model
