# Skill: REST API

SmallStack includes a lightweight REST API layer built on stock Django views. It provides JSON endpoints for CRUDView models with Bearer token authentication, FK expansion, date range filtering, and aggregation. Designed to be replaced by DRF if the project graduates.

## Overview

The API is opt-in per CRUDView. When enabled, `get_urls()` generates JSON list and detail endpoints alongside the existing HTML views. Authentication uses API tokens (Bearer scheme) or falls back to session auth. The URL prefix is configurable via `SMALLSTACK_API_PREFIX` (default: `"api/"`).

## File Locations

```
apps/smallstack/
├── api.py                 # build_api_urls(), auth, serialization, export, aggregation, docs views
├── openapi.py             # build_openapi_spec() — OpenAPI 3.0.3 generator
├── crud.py                # CRUDView — enable_api flag, get_urls() integration
├── middleware.py           # RequestIDMiddleware — X-Request-ID on every response
├── templates/smallstack/api/
│   ├── swagger.html       # Swagger UI (CDN-loaded, /api/docs/)
│   └── redoc.html         # ReDoc (CDN-loaded, /api/redoc/)
```

## How It Works

1. Set `enable_api = True` on your CRUDView
2. `CRUDView.get_urls()` calls `build_api_urls(cls)` to add JSON endpoints
3. Authentication checks Bearer token first, then session
4. Permissions mirror the CRUDView's mixin chain (e.g., `StaffRequiredMixin` → 403 for non-staff)
5. Per-object checks via `can_update()` and `can_delete()` hooks

**Safety warning:** If `enable_api = True` is set with no mixins, a warning is emitted at startup. This catches accidentally public API endpoints.

## Enabling the API

```python
class WidgetCRUDView(CRUDView):
    model = Widget
    fields = ["name", "category", "is_active"]
    url_base = "manage/widgets"
    enable_api = True
```

This generates:

| Method | URL | Action |
|--------|-----|--------|
| GET | `api/manage/widgets/` | List (with search, filter, paginate, export, aggregate) |
| POST | `api/manage/widgets/` | Create (if `Action.CREATE` in actions) |
| GET | `api/manage/widgets/<pk>/` | Retrieve single object |
| PUT | `api/manage/widgets/<pk>/` | Full update (if `Action.UPDATE` in actions) |
| PATCH | `api/manage/widgets/<pk>/` | Partial update (merges with existing data) |
| DELETE | `api/manage/widgets/<pk>/` | Delete (if `Action.DELETE` in actions) |

URL names: `{url_base}-api-list` and `{url_base}-api-detail`.

## Authentication

### Bearer Token

```bash
# Token is the raw key returned by create_api_token (a base64url string, ~54 chars)
curl -H "Authorization: Bearer aBcD1234efGh..." https://example.com/api/manage/widgets/
```

Create a token via CLI:

```bash
uv run python manage.py create_api_token <username>                      # default: staff
uv run python manage.py create_api_token <username> --access-level auth  # auth-level (register, password mgmt)
uv run python manage.py create_api_token <username> --access-level readonly
```

The raw key is printed once — copy it immediately. It is validated via `APIToken.authenticate(raw_key)` which looks up by prefix + SHA-256 hash.

### Token Authentication Endpoint

For SPAs and mobile apps that need programmatic login:

```
POST /api/auth/token/
Content-Type: application/json

{"username": "alice", "password": "secret123", "expires_hours": 24, "client": "ios"}

Success → 200:
{
    "token": "aBcD1234...",
    "user": {"id": 1, "username": "alice", "is_staff": true},
    "expires_at": "2026-03-27T14:00:00+00:00",
    "client": "ios"
}

Bad credentials → 401: {"errors": {"__all__": ["Invalid credentials"]}}
Missing fields → 400: {"errors": {"__all__": ["username and password are required"]}}
Locked out → 403:
{
    "errors": {"__all__": ["Too many failed login attempts. Please try again later."]},
    "retry_after_seconds": 900
}
```

The 403 lockout response also includes a `Retry-After` HTTP header (seconds).

This endpoint:
- **Upserts one login token per user and client** — finds the user's active login token for that `client`, regenerates the key, and updates expiry. The old raw key immediately stops working. `client` is optional (a device or app name, at most 60 characters, no control characters; `400` otherwise): without it a login rotates the user's one default token, as before, so two clients that both leave it out sign each other out. Send a `client` from each app (`"web"`, `"ios"`, `"cli"`) and each keeps its own token, refreshed and logged out on its own. The response echoes `client` when one was sent. A user keeps at most `SMALLSTACK_LOGIN_TOKENS_PER_USER` (default 10) named-client tokens; a new client past that revokes the least recently used. The token shows in the token manager as `Login token (<client>)`.
- `expires_hours` is optional (default: `SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS`, capped at `SMALLSTACK_LOGIN_TOKEN_MAX_HOURS`)
- Response includes `expires_at` (ISO 8601)
- Validates credentials via Django's `authenticate()`
- Respects `axes` rate limiting — returns JSON 403 (not HTML) when locked out (see below)
- Is `@csrf_exempt` for cross-origin use
- To logout, call `POST /api/auth/logout/` to revoke server-side, or call this endpoint again to replace the key.

### Rate Limiting (axes)

The token endpoint integrates with `django-axes` to prevent brute-force attacks. After `AXES_FAILURE_LIMIT` failed attempts (default: 5), the endpoint returns a JSON 403 instead of 401:

```json
{
    "errors": {"__all__": ["Too many failed login attempts. Please try again later."]},
    "retry_after_seconds": 900
}
```

The response includes a `Retry-After` HTTP header with the cooldown period in seconds. During lockout, even correct credentials are rejected with 403.

Two scenarios are handled:

1. **Already locked out** — if the user/IP combination is locked before `authenticate()` runs, the endpoint returns 403 immediately without touching the database
2. **Just hit the limit** — if this attempt is the Nth failure that triggers lockout, the endpoint intercepts the response and returns JSON 403 (instead of the HTML 403 that axes middleware would normally produce)

This ensures API consumers always receive JSON responses, never HTML lockout pages.

Lockout is configured in `config/settings/smallstack.py`:

| Setting | Default | Description |
|---------|---------|-------------|
| `AXES_FAILURE_LIMIT` | `5` | Failed attempts before lockout |
| `AXES_COOLOFF_TIME` | `0.25` (hours) | Lockout duration (15 minutes) |
| `AXES_LOCKOUT_PARAMETERS` | `["username", "ip_address"]` | Lock per username+IP combination |
| `AXES_RESET_ON_SUCCESS` | `True` | Reset failure count after successful login |

### Rate limits per token

Every API token has a budget a minute, counted separately for **reads**
(`GET`/`HEAD`, read-only MCP tools, MCP `resources/read`) and **writes**
(everything else, write MCP tools). Every answer to a limited token's call
carries `X-RateLimit-Limit` / `-Remaining` / `-Reset` (the minute's end, Unix
time), so a client can pace itself. Over it, the call is refused before anything
runs: REST answers **`429`** with `"code": "rate_limited"` and `Retry-After`
(seconds to the next minute). Over MCP the answer is one object,
`{"code": "rate_limited", "message", "retry_after"}`, with `Retry-After` on the
response: a tool call refuses with it as its result (HTTP 200, `isError`, as MCP
tool errors are), and `resources/read`, which has no result to refuse in, with
HTTP `429` and JSON-RPC error `-32029` carrying it as `data`. **Browser sessions are never limited**, so the site's own pages and
dashboards aren't affected; only callers using an API token are.

| Where the numbers come from (first wins) | How to change it |
|---|---|
| The token's own limit: one number for reads and writes; `0` = no limit | its page (`/smallstack/tokens/<pk>/` → Rate limit), or `sc token limit <prefix> <n\|site\|none>` |
| The site's limits, as edited | `/smallstack/api/limits/` (the API pages' **Limits** tab), or `sc token limit --read N --write N --staff-multiplier N [--on\|--off]` |
| `SMALLSTACK_API_RATE_LIMITS` in settings: the defaults | `config/settings/smallstack.py`; *Reset to defaults* / `sc token limit --reset` returns to them |

The shipped defaults: **120 reads and 30 writes a minute** per token; a staff
account's tokens get **×2**. `enabled: False` (setting, page or `--off`) turns
every limit off. Changing the site's limits or a token's own needs
`smallstack.change_ratelimitpolicy` (or a superuser), so a token's owner can't
raise their own. Edits reach every server process within 10 seconds.

One budget across every endpoint, split only into reads and writes: an agent
can reason about one number, and the headers tell it where it stands. The
counts are one row a token a minute (`RateLimitWindow`, an atomic `UPDATE`), so
every process shares them on SQLite or Postgres without a cache server. The
Limits page shows the busiest tokens of the last hour and how many calls each
had refused; a token refused 10+ calls in an hour is also a threat signal on the
Activity tab. Floods from many addresses belong at the proxy (kamal-proxy,
Cloudflare), not here. `apps/smallstack/rate_limits.py`.

### Session (Browser)

If the user is logged in via Django session, API endpoints work without a token.
**Writes on a session need the CSRF token**, as a form post does: send the
`X-CSRFToken` header (the `csrftoken` cookie's value). A session is ambient — any
page the browser has open could make it send one — so a POST/PUT/PATCH/DELETE with
a session and no token is refused with 403. Reads don't need it, and token
callers (Bearer/Basic) are unaffected: scripts, SPAs on another origin and other
servers should use a token.

There is no switch to turn this off: the `SMALLSTACK_API_SESSION_CSRF` escape
hatch was removed in 0.36.0, and a project that still sets it gets a
`manage.py check` warning (`smallstack.W002`). A script that writes on a session
sends the header or moves to a token.

## Token Types & Access Levels

### Token Types

| Type | Created By | Purpose |
|------|-----------|---------|
| `login` | `POST /api/auth/token/` or `POST /api/auth/register/` | User session token. One per user and `client` (upserted; one default when no `client` is sent). Has expiry. No access level — inherits user permissions. |
| `manual` | Token Manager UI or `create_token()` management command | System/service tokens. Can have an access level. No expiry unless explicitly set. |

### Access Levels (Manual Tokens Only)

| Access Level | CRUDView Read | CRUDView Write | Auth Management APIs |
|-------------|--------------|----------------|---------------------|
| `auth` | Yes | Yes | Yes (register, password, deactivate) |
| `staff` | Yes | Yes | No (403) |
| `readonly` | Yes | No (403) | No (403) |

Login tokens have no access level — they inherit the authenticated user's permissions (staff status, per-object checks, etc.).

## Auth Management API

These endpoints handle user lifecycle operations. All are `@csrf_exempt` for cross-origin use.

| Endpoint | Auth Required | Purpose |
|----------|--------------|---------|
| `POST /api/auth/token/` | None (credentials) | Login — upsert token |
| `POST /api/auth/logout/` | Any Bearer | Revoke caller's token |
| `POST /api/auth/register/` | Auth-level token, owner holds `add_user` | Create user + login token |
| `GET /api/auth/me/` | Any Bearer | Get current user info |
| `POST /api/auth/password/` | Any Bearer | Change own password |
| `GET /api/auth/password-requirements/` | None (public) | List password validation rules |
| `POST /api/auth/users/<id>/password/` | Auth-level token, owner holds `change_user` | System password change |
| `POST /api/auth/users/<id>/deactivate/` | Auth-level token, owner holds `change_user` | Deactivate user + revoke tokens |
| `GET /api/auth/users/` | Auth-level token, owner holds `view_user` | List/search users |
| `GET /api/auth/users/<id>/` | Auth-level token, owner holds `view_user` | User detail |
| `PATCH /api/auth/users/<id>/` | Auth-level token, owner holds `change_user` | Update user fields |
| `POST /api/auth/token/refresh/` | Login Bearer | Refresh login token |

Every "auth-level token" row also needs the token's **owner** to be active staff, and each write
needs the user model's permission shown (`accounts.view_user` / `accounts.add_user` / `accounts.change_user`), the same bar
as the User Manager. Only a superuser's token may change a superuser's account. Setting another
account's password, or changing its `email` with `PATCH`, also needs the owner to hold every
permission that account holds (the subset rule; 403 names the missing ones). An auth-level token
can be minted only by a superuser, and its level can't be changed afterwards. Account changes made
through these endpoints are recorded in Access with the token's owner as the actor (source
`rest:<path>`).

### POST /api/auth/logout/

Revokes the caller's token server-side. The token immediately stops working.

```
POST /api/auth/logout/
Authorization: Bearer <any-token>

Success → 200: {"message": "Logged out"}
```

### POST /api/auth/register/

Creates a new user (always non-staff, non-superuser) and returns a login token. Requires an auth-level Bearer token and `SMALLSTACK_API_REGISTER_ENABLED=True`.

```
POST /api/auth/register/
Authorization: Bearer <auth-level-token>
Content-Type: application/json

{"username": "alice", "password": "secret123", "email": "alice@example.com"}

Success → 201:
{
    "token": "aBcD1234...",
    "user": {"id": 2, "username": "alice", "is_staff": false},
    "expires_at": "2026-03-27T14:00:00+00:00"
}

Duplicate username → 400: {"errors": {"username": ["A user with that username already exists."]}}
Registration disabled → 403: {"errors": {"__all__": ["Registration is disabled"]}}
```

### GET /api/auth/me/

Returns the authenticated user's profile. Works with any Bearer token.

```
GET /api/auth/me/
Authorization: Bearer <any-token>

→ 200: {"id": 1, "username": "alice", "is_staff": true}
```

### POST /api/auth/password/

Self-service password change. Requires the current password.

```
POST /api/auth/password/
Authorization: Bearer <any-token>
Content-Type: application/json

{"current_password": "old123", "new_password": "new456"}

Success → 200: {"message": "Password updated"}
Wrong password → 400: {"errors": {"__all__": ["Current password is incorrect"]}}
```

### POST /api/auth/users/\<id\>/password/

System password change (no current password required). Requires an auth-level token.

```
POST /api/auth/users/5/password/
Authorization: Bearer <auth-level-token>
Content-Type: application/json

{"new_password": "new456"}

Success → 200: {"message": "Password updated"}
User not found → 404: {"errors": {"__all__": ["User not found"]}}
```

### POST /api/auth/users/\<id\>/deactivate/

Deactivates a user account and revokes all their active tokens. Requires an auth-level token.

```
POST /api/auth/users/5/deactivate/
Authorization: Bearer <auth-level-token>

Success → 200: {"message": "User deactivated"}
User not found → 404: {"errors": {"__all__": ["User not found"]}}
```

### GET /api/auth/password-requirements/

Returns the active Django password validation rules as a list of human-readable strings. No authentication required — useful for showing requirements in registration/password-change forms before submission.

```
GET /api/auth/password-requirements/

→ 200:
{
    "requirements": [
        "Your password must contain at least 8 characters.",
        "Your password can't be a commonly used password.",
        "Your password can't be entirely numeric."
    ]
}
```

### GET /api/auth/users/

List and search users. Requires an auth-level token. Returns paginated results with extended user fields.

```
GET /api/auth/users/?q=alice&page=1&page_size=25
Authorization: Bearer <auth-level-token>

→ 200:
{
    "count": 1,
    "page": 1,
    "total_pages": 1,
    "next": null,
    "previous": null,
    "results": [
        {
            "id": 2, "username": "alice", "email": "alice@example.com",
            "is_staff": false, "first_name": "Alice", "last_name": "Smith",
            "is_active": true, "date_joined": "2026-03-20T14:00:00+00:00"
        }
    ]
}
```

Query parameters:
- `?q=` (alias `?search=`) — searches `username` and `email` (case-insensitive contains)
- `?page=` / `?page_size=` — pagination (same semantics as CRUDView list)

### GET /api/auth/users/\<id\>/

User detail. Returns extended user JSON (same fields as list results).

```
GET /api/auth/users/2/
Authorization: Bearer <auth-level-token>

→ 200:
{
    "id": 2, "username": "alice", "email": "alice@example.com",
    "is_staff": false, "first_name": "Alice", "last_name": "Smith",
    "is_active": true, "date_joined": "2026-03-20T14:00:00+00:00"
}
```

### PATCH /api/auth/users/\<id\>/

Update user fields. Only these fields are allowed: `email`, `first_name`, `last_name`, `is_staff`, `is_active`. Unknown fields return 400 with per-field errors.

```
PATCH /api/auth/users/2/
Authorization: Bearer <auth-level-token>
Content-Type: application/json

{"first_name": "Alice", "is_staff": true}

Success → 200: (updated user JSON)
Unknown field → 400: {"errors": {"username": ["Field 'username' is not allowed"]}}
Duplicate email → 400: {"errors": {"email": ["A user with that email already exists."]}}
```

Empty body `{}` returns 200 with the unchanged user.

### POST /api/auth/token/refresh/

Refresh a login token — regenerates the key and extends the expiry. The old key immediately stops working. Only login tokens can be refreshed; manual tokens are rejected with 403.

```
POST /api/auth/token/refresh/
Authorization: Bearer <login-token>
Content-Type: application/json

{"expires_hours": 48}   ← optional

Success → 200:
{
    "token": "newKey1234...",
    "user": {"id": 1, "username": "alice", "is_staff": false},
    "expires_at": "2026-03-29T14:00:00+00:00"
}

Manual token → 403: {"errors": {"__all__": ["Only login tokens can be refreshed"]}}
Expired token → 401: {"errors": {"__all__": ["Invalid token"]}}
```

- `expires_hours` defaults to `SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS`, capped at `SMALLSTACK_LOGIN_TOKEN_MAX_HOURS`
- Response shape matches the login endpoint (`POST /api/auth/token/`)
- Expired tokens are rejected at the auth layer (401) — they cannot be refreshed

### GET /api/schema/

Returns a schema of all registered CRUDView API endpoints and auth endpoints. No authentication required.

```
GET /api/schema/

→ 200:
{
    "endpoints": [
        {
            "url": "/api/explorer/monitoring/heartbeat/",
            "model": "Heartbeat",
            "methods": ["DELETE", "GET", "PATCH", "POST", "PUT"],
            "fields": ["timestamp", "status", "response_time_ms", "note"],
            "list_fields": [...],
            "detail_fields": [...],
            "search_fields": [...],
            "filter_fields": [...],
            "expand_fields": [...],
            "aggregate_fields": [...],
            "extra_fields": [...],
            "export_formats": [...],
            "ordering_fields": [...]
        }
    ],
    "auth": {
        "login": "/api/auth/token/",
        "logout": "/api/auth/logout/",
        "register": "/api/auth/register/",
        "me": "/api/auth/me/",
        "password": "/api/auth/password/",
        "password_requirements": "/api/auth/password-requirements/",
        "users": "/api/auth/users/",
        "token_refresh": "/api/auth/token/refresh/"
    }
}
```

### GET /api/dashboard/widgets/

Returns all registered dashboard widgets as JSON. Requires a staff-level token (or staff session). Each widget exposes its title, icon, URL, order, group, and a `data` dict with headline/detail plus any `extra` fields.

```
GET /api/dashboard/widgets/?group=Monitoring&dashboard_only=1
Authorization: Bearer <staff-token>

→ 200:
{
  "widgets": [
    {
      "title": "Activity",
      "icon": "<svg>...</svg>",
      "order": 20,
      "widget_type": "card",
      "span": 1,
      "on_dashboard": true,
      "url": "/activity/",
      "data": {
        "headline": "1,234 requests",
        "detail": "42 in last 24h",
        "extra": {"total": 1234, "last_24h": 42, "window_hours": 24}
      },
      "group": "Monitoring",
      "app_label": "activity",
      "model_name": "requestlog"
    }
  ]
}
```

Query params: `?group=<name>`, `?app=<app_label>`, `?dashboard_only=1`. See `dashboard-widgets.md` for the full widget protocol.

### OPTIONS on CRUDView Endpoints

`OPTIONS` on any CRUDView API endpoint returns field types and constraints without authentication. Useful for building dynamic forms.

```
OPTIONS /api/explorer/monitoring/heartbeat/

→ 200:
{
    "fields": {
        "timestamp": {"type": "datetime", "required": true},
        "status": {"type": "choice", "required": true, "choices": [["ok", "Ok"], ["fail", "Fail"]]},
        "response_time_ms": {"type": "integer", "required": true, "min_value": 0}
    },
    "methods": ["DELETE", "GET", "PATCH", "POST", "PUT"],
    "ordering_fields": ["timestamp", "status", "response_time_ms", "note"]
}
```

Field types include: `string`, `text`, `integer`, `float`, `decimal`, `boolean`, `date`, `datetime`, `time`, `email`, `url`, `choice`, `fk`, `file`. Extra fields (from `api_extra_fields`) are marked `read_only: true`.

### GET /api/schema/openapi.json

Returns an OpenAPI 3.0.3 specification for all registered API endpoints. No authentication required. Useful for code generation, Swagger UI, and frontend SDK tooling.

```
GET /api/schema/openapi.json

→ 200:
{
    "openapi": "3.0.3",
    "info": {"title": "SmallStack API", "version": "1.0.0", ...},
    "paths": {
        "/api/explorer/monitoring/heartbeat/": {...},
        "/api/auth/token/": {...},
        ...
    },
    "components": {
        "schemas": {"Heartbeat": {...}, "Error": {...}},
        "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}
    }
}
```

The spec includes:
- All CRUDView endpoints with request/response schemas
- All auth endpoints (token, register, me, password, users, logout, etc.)
- Component schemas derived from Django model/form fields
- Bearer token security scheme
- Paginated list response envelope

Import into Swagger UI, Postman, or use with code generators like `openapi-typescript` or `openapi-generator`.

### Interactive API Documentation

SmallStack includes built-in Swagger UI and ReDoc pages — no Python packages needed:

| URL | Tool | Purpose |
|-----|------|---------|
| `/api/docs/` | Swagger UI | Interactive "try it out" explorer |
| `/api/redoc/` | ReDoc | Clean, readable API reference |

Both load from CDN and consume the OpenAPI spec at `/api/schema/openapi.json`. Templates are at `apps/smallstack/templates/smallstack/api/`. The views set a per-response CSP to allow `cdn.jsdelivr.net`. See the `api-discovery.md` skill for details.

### Request ID (X-Request-ID)

Every API response includes an `X-Request-ID` header. The `RequestIDMiddleware` (first in the middleware stack) either reuses an incoming `X-Request-ID` from a load balancer, when it is 1–128 characters of `A–Z a–z 0–9 . _ : @ / + = -`, or generates `req_{uuid}` (a header with anything else, such as a space or a control character, is replaced, never echoed). The ID is:

- Stored on `request.id` for use in any downstream code
- Returned in the `X-Request-ID` response header
- Recorded in `RequestLog.request_id` by `ActivityMiddleware`

This allows correlating client-reported errors to specific server-side log entries. Clients should capture and log the `X-Request-ID` from error responses for debugging.

### Architecture Notes

**Single-session token upsert:** The login endpoint (`POST /api/auth/token/`) maintains one active login token per user. Calling it again regenerates the key and immediately invalidates the previous one. This is a security feature — not a bug. Clients should store the token and re-authenticate when it expires rather than expecting multiple concurrent sessions.

**Registration requires auth-level token by design:** The `POST /api/auth/register/` endpoint requires an auth-level Bearer token because registration is a privileged, system-initiated operation — not public self-service. Auth-level tokens belong on servers, never in browser JavaScript. For frontend apps that need user registration, use a backend proxy:

1. React/frontend calls YOUR backend's registration endpoint (no token in the browser)
2. Your backend holds the auth-level token server-side
3. Your backend calls SmallStack's `/api/auth/register/` on behalf of the user

**Token lifecycle:** Login → token → use → refresh (extends session) → logout (revokes). Login tokens are for user sessions (one per user, upserted). Manual tokens are for system/service use (can have access levels). Auth-level tokens gate privileged operations like user management and registration.

**Staff requirement for CRUD APIs:** CRUDViews that use `StaffRequiredMixin` (the default in most SmallStack examples) return 403 for non-staff users. Newly registered users are always non-staff. To give API users access to CRUD endpoints, either promote them to staff via Django admin, or use `LoginRequiredMixin` instead of `StaffRequiredMixin` on CRUDViews that should be accessible to all authenticated users.

## Permission Checking

1. **Authentication** — Bearer token or session. Returns 401 if neither.
2. **Mixin permissions** — Inspects `crud_config.mixins` for `StaffRequiredMixin`. Returns 403 if user is not staff.
3. **Access level enforcement** — Manual tokens with `readonly` access level are blocked from POST/PUT/PATCH/DELETE on CRUDView endpoints (403). Staff tokens can read+write CRUDView endpoints but cannot access auth management APIs. Auth tokens can do everything.
4. **Per-object permissions** — `crud_config.can_update(obj, request)` and `crud_config.can_delete(obj, request)` checked on detail endpoint.
5. **Action checks** — Returns 405 if the HTTP method's action isn't in `crud_config.actions`.

## Request/Response Format

### List

```
GET api/manage/widgets/
Authorization: Bearer <token>

Response:
{
    "count": 42,
    "page": 1,
    "total_pages": 2,
    "next": "/api/manage/widgets/?page=2",
    "previous": null,
    "results": [
        {"id": 1, "name": "Widget A", "category": {"id": 3, "name": "Tools"}, "is_active": true},
        ...
    ]
}
```

Pages with `?page=` and `?page_size=` (alias `?limit=`, the MCP `list_*` tools' name; `page_size` wins if both are sent). Supports `?q=` search (alias `?search=`; if `search_fields` set — on a list without them a search is a 400, not every row), django-filter parameters (if `filter_fields` set), `?expand=` for FK expansion, `?count_by=`/`?sum=`/`?avg=` for aggregation, and `?format=csv` or `?format=json` for file downloads (if `export_formats` set).

A parameter this API spells otherwise is refused with a 400 naming the right one, not ignored: `sort`, `sort_by`, `order`, `order_by` → `ordering`; `per_page`, `pagesize` → `page_size`; `page_number` → `page`; `query` → `q` (unless the list has a filter field by that name).

#### Filter Value Formats

| Field Type | Filter Value | Example |
|------------|-------------|---------|
| ForeignKey | Primary key (integer) | `?category=1` |
| BooleanField | `true` or `false` (lowercase) | `?in_stock=true` |
| CharField with choices | Choice **value**, not display name | `?status=active` (not `?status=Active`) |
| DateField | ISO date string | `?due_date=2026-03-20` |
| DateField (range) | `__gte`, `__lte`, `__gt`, `__lt` suffixes | `?created_at__gte=2026-03-01` |

#### Smart Date Filtering

Date and DateTime fields in `filter_fields` automatically get range lookups:

```
?created_at__gte=2026-03-01                              → on or after March 1
?created_at__lte=2026-03-31                              → on or before March 31
?created_at__gte=2026-03-01&created_at__lte=2026-03-31  → March only
?created_at=2026-03-20                                   → exact (still works)
```

This is automatic — no configuration needed. Any Date/DateTime field in `filter_fields` gets `exact`, `gte`, `lte`, `gt`, and `lt` lookups. Non-date fields keep exact match only.

#### Pagination

The `page_size` parameter overrides the default page size (capped at 1000):

```
GET /api/tasks/?page_size=200    → up to 200 results per page
GET /api/tasks/?page_size=9999   → capped at 1000
```

Useful for populating `<select>` dropdowns where you need all options in one call:

```js
const allTasks = await fetch('/api/tasks/?page_size=500').then(r => r.json());
// allTasks.results has up to 500 items — enough for any dropdown
```

The `page` parameter accepts numbers or named aliases:

| Value | Resolves to |
|-------|-------------|
| `1`, `2`, ... | That page number (clamped to valid range) |
| `first` | Page 1 |
| `last` | Last page |
| `next` | Current page + 1 (clamped) |
| `prev` / `previous` | Current page - 1 (clamped) |

Out-of-range numbers are clamped (e.g., `?page=9999` returns the last page, `?page=0` returns page 1). Invalid strings default to page 1. Aliases are case-insensitive.

The response includes `page` (current) and `total_pages` alongside `count`, `next`, and `previous`.

#### Ordering

Sort results with `?ordering=`:

```
GET /api/tasks/?ordering=-created_at          → newest first
GET /api/tasks/?ordering=name                 → alphabetical
GET /api/tasks/?ordering=-status,name         → by status desc, then name asc
```

- Comma-separated fields, each optionally prefixed with `-` for descending
- Only fields in `list_fields` and `api_extra_fields` are orderable
- Invalid fields are silently ignored (no 400 — matches Django/DRF convention)
- Ordering is preserved in `next`/`previous` pagination URLs
- Available ordering fields are listed in `GET /api/schema/` and `OPTIONS` responses

User list endpoint (`GET /api/auth/users/`) also supports ordering by `username`, `email`, `pk`.

### Detail

```
GET api/manage/widgets/1/

Response:
{"id": 1, "name": "Widget A", "category": {"id": 3, "name": "Tools"}, "is_active": true}
```

### Create

```
POST api/manage/widgets/
Content-Type: application/json

{"name": "New Widget", "category": "Tools", "is_active": true}

Success: 201 with serialized object
Errors: 400 with {"errors": {"field": ["message"]}}
```

### Update (PUT/PATCH)

```
PATCH api/manage/widgets/1/
Content-Type: application/json

{"category": "Updated"}

Success: 200 with serialized object
```

PATCH merges incoming data with the existing object's values. PUT requires all fields.
A form-only field whose blank means "clear" (a post's `tag_names`) is kept by a PATCH or an MCP
`update_*` that leaves it out: the form lists it in `kept_when_absent`; send it blank to clear it.
A key the write didn't take (unknown, read-only, or a field the form locks, such as a
code-defined schedule's `description`) is named in the answer's `"ignored": [...]`, so a
200 is never read as "everything I sent was applied".

### Edits that don't overwrite each other (`ETag` / `If-Match`)

Every single-row answer (detail `GET`, a create's `201`, an update's `200`)
carries the row's version as its `ETag`: a hash of the row as stored (its columns and
its own many-to-many fields, such as a group's permissions), on every model, no field to add. Send it back in `If-Match` on `PUT` / `PATCH` / `DELETE`
and the write is made only while the row is still at that version; if someone
(a person in the browser, an agent, a script) saved it since, nothing is saved
and you get **`412`** with `"code": "conflict"` and the row's current `ETag`.
Read it again, re-apply your change, send the new ETag. Without `If-Match` a
write works as before (last write wins); `If-Match: *` only requires that the
row still exists; an `If-Match` that is blank or names no version (`""`), a quoted
`"*"` and `W/*` never match (`412`): only a bare `*` is the wildcard.
**Django admin (`/admin/`) is outside this guarantee:** its change forms carry no version, so a
save there can undo an agent's edit made while it was open. Explorer's pages for the same models
check it; point people there (or keep the admin to superusers who know it).

```
GET api/manage/widgets/1/          → ETag: "5e00bc88…"
PATCH api/manage/widgets/1/
If-Match: "5e00bc88…"
{"category": "Updated"}            → 200, ETag: "<new version>"   (or 412: changed since you read it)
```

The comparison runs in the write's transaction with the row locked, so two
writers holding the same version can't both pass. Columns the system rewrites as
a row is *used* aren't part of the version (a model lists them in
`row_version_ignore`; an account's `last_login` is always left out), so a token
in use or a ticking schedule can still be edited. The same check is
`if_version` / `row_version` over MCP, `--if-version` in `sc`, and a hidden
`_row_version` on the browser's edit form (`apps/smallstack/row_versions.py`).

### Delete

```
DELETE api/manage/widgets/1/

Success: 204 No Content
```

### Bulk Operations

Bulk delete and update use a single endpoint. Bulk delete is enabled by default.

```
POST api/manage/widgets/bulk/
Content-Type: application/json

# Bulk delete
{"action": "delete", "ids": [1, 2, 3]}

Success: {"deleted": [1, 2, 3], "errors": {}, "message": "Deleted 3 items"}
Partial: {"deleted": [1, 3], "errors": {"2": "Cannot delete: referenced by other records"}, "message": "Deleted 2 items, 1 error"}

# Bulk update (requires "update" in bulk_actions)
{"action": "update", "ids": [1, 2, 3], "fields": {"status": "closed"}}

Success: {"updated": [1, 2, 3], "errors": {}, "message": "Updated 3 items"}
```

Each object is processed individually — failures don't block other objects. Controlled by `bulk_actions` on CRUDView or `explorer_bulk_actions` on ModelAdmin (default: `["delete"]`).

### Error Responses

**One envelope, on every route.** Every JSON error (status 400 and up) — the CRUD API, `/api/auth/*`,
`/api/logger/*`, the dashboards, datasets, calendar, runbook and webhooks routes, and an `@api_view`
of your own — carries:

```json
{"error": {"code": "not_found", "message": "Not found"}, "errors": {"__all__": ["Not found"]}}
```

- `error.code` is one of a closed vocabulary, the same strings MCP tool refusals use:
  `invalid_argument` · `validation_error` · `not_authenticated` · `not_permitted` · `not_found` ·
  `method_not_allowed` · `conflict` · `rate_limited` · `unsupported` · `internal_error`. Branch on it.
- `error.message` is the sentence to show or log.
- A bad form adds `error.fields` (`{"<field>": ["<message>", …]}`); a route's `problems` list,
  `retry_after` / `retry_after_seconds` are copied in too.
- `errors` (the `{"__all__": [...]}` / per-field dict) and a top-level `code` are kept alongside for
  clients written against them; they go in a later release.
- An API client (a Bearer token, or `Accept: application/json`) on an `…/api/…` path that doesn't
  exist, or with a method the route doesn't take, gets the envelope too, not an HTML page or an empty
  405.

`apps/smallstack/error_envelope.py` does it (`ErrorEnvelopeMiddleware`, in `MIDDLEWARE`; `envelope()`
for a body you build yourself). MCP answers in the same object: a tool refusal is
`{"error": {"code", "message"}}` in the result, and a JSON-RPC error carries it as `error.data`.

| Status | `error.code` | When |
|--------|------|------|
| 400 | `validation_error` (+ `fields`) | Field validation failure |
| 400 | `invalid_argument` | Bad JSON, an unknown filter value or ordering field, a misspelt parameter |
| 401 | `not_authenticated` | No token, or a bad one |
| 403 | `not_permitted` | Non-staff user, a missing permission, a session write without CSRF |
| 403 | `rate_limited` (+ `retry_after_seconds`) | Too many failed logins (axes lockout) |
| 404 | `not_found` | Object doesn't exist (or isn't yours to see) |
| 405 | `method_not_allowed` | Action not in `actions` |
| 409 / 412 | `conflict` | The row changed since you read it (`If-Match`; its current `ETag` is in the response) |
| 429 | `rate_limited` | The token's rate limit for this minute (`Retry-After` header) |

## Serialization

The `_serialize()` function converts model instances:

| Field Type | JSON Value |
|------------|------------|
| Datetime/Date | ISO 8601 string |
| ForeignKey | Primary key (`.pk`) — or `{"id": pk, "name": str(obj)}` when expanded |
| Boolean | JSON boolean |
| None | JSON null |
| Everything else | String or raw value |

Always includes `id` field.

## FK Expansion

By default, ForeignKey fields serialize as integer PKs. FK expansion lets you get the related object's ID and name inline, eliminating the need for separate lookup API calls.

### Configuration

```python
class ProductCRUDView(CRUDView):
    model = Product
    fields = ["name", "category", "owner"]
    enable_api = True
    api_expand_fields = ["category"]  # always expand these FKs
```

### Query Parameter

Clients can request additional expansions per-request:

```
GET /api/products/?expand=category,owner
```

Both `api_expand_fields` (defaults) and `?expand=` (per-request) work together — the sets are merged.

### Expanded Format

```json
// Without expansion:
{"id": 1, "name": "Widget", "category": 3}

// With expansion:
{"id": 1, "name": "Widget", "category": {"id": 3, "name": "Electronics"}}
```

Nullable FKs expand to `null`. Non-FK fields in the expand list are silently ignored. The API adds `select_related()` automatically for expanded FK fields to avoid N+1 queries.

### Expansion and Edit Forms

`api_expand_fields` applies to **all** responses — list, detail, create, and update. When an edit form loads a record, FK fields arrive as objects instead of integers. Handle both formats in your frontend:

```js
// Works whether category is expanded {"id": 3, "name": "Electronics"} or raw 3
formData.category = typeof data.category === 'object' ? data.category.id : data.category
```

This pattern is safe to use unconditionally on any FK field.

## Smart Date Filtering

Date and DateTime fields in `filter_fields` automatically support range lookups — no configuration needed:

```python
filter_fields = ["status", "created_at"]
# status → exact match only
# created_at → exact, gte, lte, gt, lt (auto-detected)
```

## Aggregation

Dashboards and reports can compute aggregates server-side instead of fetching all pages client-side.

### count_by

Group counts by a field (must be in `filter_fields`):

```
GET /api/tasks/?count_by=status
→ {"counts": {"todo": 30, "in_progress": 18, "done": 12}, "count": 60, ...results...}
```

### sum / avg / min / max

Numeric aggregates (field must be in `api_aggregate_fields`):

```
GET /api/time-entries/?sum=hours
→ {"sum_hours": 681.4, "count": 166, ...results...}

GET /api/time-entries/?sum=hours&avg=hours&min=hours&max=hours
→ {"sum_hours": 681.4, "avg_hours": 4.1, "min_hours": 0.5, "max_hours": 24.0, ...}
```

### Configuration

```python
class TimeEntryCRUDView(CRUDView):
    model = TimeEntry
    fields = ["task", "hours", "date", "note"]
    enable_api = True
    api_aggregate_fields = ["hours"]   # fields that support sum/avg/min/max
    filter_fields = ["task", "date"]   # count_by works on any filter_field
```

### Composing with Filters

Filters apply before aggregation:

```
GET /api/time-entries/?status=done&date__gte=2026-03-01&sum=hours&count_by=task
→ {"counts": {"1": 45, "2": 38}, "sum_hours": 83.0, "count": 83, ...}
```

### Validation

- `count_by` on a field not in `filter_fields` → 400
- `sum`/`avg`/`min`/`max` on a field not in `api_aggregate_fields` → 400
- Empty queryset → `counts: {}`, aggregate values are `null`
- No aggregate params → response unchanged (backward compatible)

## Extra API Fields

By default, API responses only include fields from `fields` (or `list_fields`/`detail_fields`). To include read-only fields like timestamps without adding them to forms, use `api_extra_fields`:

```python
class WidgetCRUDView(CRUDView):
    model = Widget
    fields = ["name", "category", "is_active"]
    enable_api = True
    api_extra_fields = ["created_at", "updated_at"]
```

These fields are appended to every API response (list, detail, create, update) but don't appear in create/edit forms. Works with any model attribute, property, or method that returns a serializable value. Datetime fields are serialized as ISO 8601 strings (e.g., `"2026-03-20T14:26:14.308662+00:00"`).

## JSON Body Parsing

JSON request bodies are parsed and converted to Django's `QueryDict` for ModelForm compatibility:
- Lists become `.setlist()` entries (multi-value fields)
- `null` values become empty string `""`
- All values stringified for form processing

## CRUDView Integration

The API layer calls these CRUDView methods:
- `_get_url_base()`, `_get_queryset()` — base configuration
- `get_list_queryset(qs, request)` — view-level queryset filtering
- `search_fields`, `filter_fields`, `filter_class` — search and filter
- `export_formats` — allowed export types
- `paginate_by` — page size. The API respects the CRUDView's `paginate_by` value; if unset, falls back to 25 (the HTML list view is unpaginated when unset)
- `form_class` / `_make_form_class()` — forms for create/update
- `on_form_valid(request, form, obj, is_create)` — post-save hook
- `can_update(obj, request)`, `can_delete(obj, request)` — per-object permissions

## Configuration

| Setting | Default | Description |
|---------|---------|-------------|
| `SMALLSTACK_API_PREFIX` | `"api/"` | URL prefix for all API endpoints |
| `SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS` | `24` | Default expiry for login tokens |
| `SMALLSTACK_LOGIN_TOKEN_MAX_HOURS` | `168` | Maximum expiry hours (caps `expires_hours` parameter) |
| `SMALLSTACK_LOGIN_TOKENS_PER_USER` | `10` | Named-client login tokens a user keeps (`client` on `POST /api/auth/token/`); past it the least recently used is revoked |
| `SMALLSTACK_API_REGISTER_ENABLED` | `False` | Enable `POST /api/auth/register/` endpoint |

### CRUDView API Attributes

| Attribute | Default | Description |
|-----------|---------|-------------|
| `enable_api` | `False` | Generate JSON API endpoints |
| `api_extra_fields` | `[]` | Read-only fields appended to API responses |
| `api_expand_fields` | `[]` | FK fields always expanded as `{"id": pk, "name": str(obj)}` |
| `api_aggregate_fields` | `[]` | Numeric fields that support `?sum=`, `?avg=`, `?min=`, `?max=` |
| `search_fields` | `[]` | Fields for `?q=` / `?search=` search |
| `filter_fields` | `[]` | Fields for query-param filtering (django-filter). Date/DateTime fields auto-get range lookups. Also used for `?count_by=`. |
| `filter_class` | `None` | Custom django-filters FilterSet class |
| `export_formats` | `[]` | `["csv", "json"]` for `?format=` export |

### Explorer API Attributes

When using Explorer registration, prefix with `explorer_`:

| ModelAdmin Attribute | Maps to |
|---------------------|---------|
| `explorer_enable_api` | `enable_api` |
| `explorer_export_formats` | `export_formats` |
| `explorer_api_extra_fields` | `api_extra_fields` |
| `explorer_api_expand_fields` | `api_expand_fields` |
| `explorer_api_aggregate_fields` | `api_aggregate_fields` |

## CORS Configuration

SmallStack includes `django-cors-headers` for cross-origin API access. If your frontend runs on a different origin (e.g., React on port 3000, Django on port 8000), set `CORS_ALLOWED_ORIGINS` in your `.env`:

```bash
# .env
CORS_ALLOWED_ORIGINS=http://localhost:3000,http://localhost:5173
```

This is already wired up in `config/settings/base.py` — no code changes needed. The middleware is installed and reads from the environment variable. By default (empty string), no cross-origin requests are allowed.

**Dev mode auto-config:** In development (`DEBUG=True`), if no `CORS_ALLOWED_ORIGINS` are set, SmallStack automatically allows requests from any `localhost` or `127.0.0.1` port. This means React on port 3000, Vite on port 5173, etc. all work out of the box with no configuration needed.

For production, set the actual frontend domain:

```bash
CORS_ALLOWED_ORIGINS=https://app.example.com
```

**Reading response headers cross-origin:** `CORS_ALLOWED_ORIGINS` controls which origins may call the API at all, but it does **not** by itself make custom response headers readable by `fetch()`/`XMLHttpRequest`. Per the Fetch spec, a cross-origin response only exposes the CORS-safelisted headers (`Cache-Control`, `Content-Language`, `Content-Type`, `Expires`, `Last-Modified`, `Pragma`) to JS by default — anything else, like `X-Request-ID`, is on the wire but `response.headers.get(...)` returns `null` unless the server lists it in `Access-Control-Expose-Headers`. SmallStack sets this for you:

```python
# config/settings/base.py
CORS_EXPOSE_HEADERS = ["X-Request-ID"]
```

If you add your own custom response header, add it to `CORS_EXPOSE_HEADERS` or cross-origin frontends won't be able to read it — this is easy to miss because same-origin requests (e.g. the admin UI itself) work fine without it, and only fail from an actual cross-origin JS client.

## Custom (Non-CRUD) Endpoints

Not every endpoint fits the CRUD pattern. For actions, integrations, reports, and multi-model workflows, use the `api_view` decorator instead of `enable_api`. It provides the same auth, error handling, and JSON conventions without requiring a CRUDView.

```python
from apps.smallstack.api import api_view, api_error

@api_view(methods=["POST"], require_staff=True)
def run_sync(request):
    target = request.json.get("target")
    if not target:
        return api_error("target is required", 400)
    count = sync_external_system(target)
    return {"synced": count}
```

See **`custom-api-endpoints.md`** for the full reference: parameters, return conventions, error handling, and examples.

## Best Practices

1. **Use `enable_api` only on CRUDViews that need external access** — not every model needs an API
2. **Use `@api_view` for non-CRUD endpoints** — actions, webhooks, reports, orchestration. See `custom-api-endpoints.md`.
3. **Token management** — create tokens via CLI, auth endpoint, or Django admin
4. **Permissions cascade** — API respects the same `mixins` as HTML views. A warning is emitted if `enable_api=True` with no mixins.
5. **No third-party dependency** — built on stock Django views, not DRF
6. **CSRF exempt** — API views use `@csrf_exempt` (required for external API clients)
7. **Filters apply to exports and aggregates** — `?q=search&format=csv` exports only matching rows; `?status=done&sum=hours` aggregates only matching rows
8. **Designed to be replaced** — if you need DRF, delete `api.py` and write viewsets; filters, tokens, and models transfer directly. No conflicts with DRF, dj-rest-auth, or allauth.
