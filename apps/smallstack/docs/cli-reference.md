# CLI Reference

Every command-line tool SmallStack provides — `manage.py` commands, Make targets, and system tools — in one place. Use this as a lookup; for narrative how-to-debug-X-with-this-tool, follow the cross-links to the dedicated skill docs.

> **Vibe-coding tip**: If you're working with Claude or another AI agent, point it at `docs/skills/cli-tools.md`. That file is a decision tree from "I need to do X" to "run command Y" — purpose-built for the agent to pick the right tool without scanning every command.

## At a glance

| Category | Tool | One-line purpose |
|---|---|---|
| Setup | `make setup` | Install deps + migrate + create dev superuser |
| Dev | `make run` | Start dev server on port 8005 |
| Test | `make test` | Run pytest on every core |
| Lint | `make lint` / `make lint-fix` | Ruff + mypy / ruff autofix |
| Diagnose | `make mcp-doctor` / `manage.py api_doctor` | In-process health checks |
| Smoke | `make mcp-test` / `make api-test` | HTTP smoke tests against a running server |
| Auth | `manage.py create_api_token` | Mint a token for a user |
| DB | `make backup` | SQLite backup with retention |
| Search | `manage.py rebuild_search_index` / `search_doctor` | Rebuild FTS index / diagnose search |
| Tasks | `manage.py db_worker` / `reap_tasks` | Run the task worker (with worker heartbeat) / fail tasks whose worker died |
| Webhooks | `manage.py webhook` / `webhook_doctor` / `run_due_deliveries` | Webhook ops (status/test/replay/bulk-replay/pair) / diagnose / retry tick |
| Visual | `manage.py screenshot_auth` + `shot-scraper` | Authenticated browser screenshots |
| Templates | `manage.py template_hygiene` | List inline scripts, handlers and style blocks (CSP migration) |
| Docs | `make skills-index` | Rebuild `docs/skills/index.json` from the README skill tables |
| CLI | `manage.py sc` (`sc` shim) | Framework CLI: CRUD over any CRUDView (`ls/get/describe/new/set/rm`) + ops verbs (`doctor/backup/token/status/index/webhook/commands`) — see [`docs/skills/sc-cli.md`](../../../docs/skills/sc-cli.md) |
| Deploy | `make deploy` / `make logs` | Kamal deploy + tail logs |

---

## `manage.py` commands

All commands run as `uv run python manage.py <name>`. The `uv run` prefix activates the project's `.venv` automatically — there's nothing to install or activate.

### Diagnostics

#### `api_doctor`

Diagnose the REST API surface end-to-end. Same checks as the [`/smallstack/api/` Health page](api-doctor.md).

```bash
uv run python manage.py api_doctor                           # full report + self-test
uv run python manage.py api_doctor --no-self-test            # skip the HTTP self-test
uv run python manage.py api_doctor --json                    # machine-readable
uv run python manage.py api_doctor --check-only              # exit 1 on any FAIL
uv run python manage.py api_doctor --explain                 # dump every registered endpoint
uv run python manage.py api_doctor --explain /api/orders/    # filter to one path
```

| Flag | What it does |
|---|---|
| `--no-self-test` | Skip the in-process token-mint + HTTP roundtrip |
| `--json` | Emit JSON to stdout; composes with `--explain` |
| `--check-only` | Exit non-zero if any check FAILs (for CI) |
| `--explain [PATH]` | Dump endpoint registry — model, URL name, filter/search/ordering fields. Optional path filter |

Use when: setting up SmallStack as an API server, debugging "Swagger is empty," investigating a customer 401 report, or running pre-deploy sanity in CI. See [`api-doctor.md`](api-doctor.md) for the decision tree.

#### `mcp_doctor`

Diagnose the MCP server end-to-end. Same checks as the [`/smallstack/mcp/` Health page](mcp-admin.md).

```bash
uv run python manage.py mcp_doctor                           # full report + self-test
uv run python manage.py mcp_doctor --no-self-test
uv run python manage.py mcp_doctor --json
uv run python manage.py mcp_doctor --check-only
uv run python manage.py mcp_doctor --explain                 # dump every MCP tool's inputSchema
uv run python manage.py mcp_doctor --explain create_ticket   # one tool only
```

| Flag | What it does |
|---|---|
| `--no-self-test` | Skip the test-client JSON-RPC smoke |
| `--json` | Machine-readable output |
| `--check-only` | Exit non-zero on FAIL |
| `--explain [TOOL]` | Dump tool descriptions + inputSchemas — what Claude sees |

Use when: Claude Desktop fails to attach, `tools/list` is unexpectedly empty, you're chasing "Claude doesn't know it can filter by status." See [`mcp-debugging.md`](mcp-debugging.md).

#### `api_smoke`

End-to-end smoke test against a **running** HTTP server (proxy + middleware + WSGI). Where `api_doctor` runs in-process via the test client, this hits the real network. Equivalent to `make api-test`.

```bash
uv run python manage.py api_smoke                            # http://localhost:8005
uv run python manage.py api_smoke --base-url https://prod.example.com
uv run python manage.py api_smoke --user alice               # mint token under specific user
uv run python manage.py api_smoke --endpoint /api/widgets/   # specific endpoint
uv run python manage.py api_smoke --endpoint __skip__        # skip sample call (registry empty)
uv run python manage.py api_smoke --json                     # CI-friendly
uv run python manage.py api_smoke --quiet                    # output only on failure
```

Exit codes: `2` = could not connect, `3` = HTTP error, `4` = response shape unexpected.

#### `mcp_smoke`

End-to-end smoke test for MCP against a running server. Mints a token, runs `tools/list`, calls a sample tool, revokes. Equivalent to `make mcp-test`.

```bash
uv run python manage.py mcp_smoke
uv run python manage.py mcp_smoke --url https://prod.example.com/mcp
uv run python manage.py mcp_smoke --user alice
uv run python manage.py mcp_smoke --tool create_ticket
uv run python manage.py mcp_smoke --json
uv run python manage.py mcp_smoke --quiet
```

### Auth & users

#### `create_api_token`

Mint a token for a user from the CLI. The canonical scripted path — CI, deploy hooks, automation. For interactive use, [the `/smallstack/tokens/` UI](api-tokens.md) is cleaner.

```bash
uv run python manage.py create_api_token alice
uv run python manage.py create_api_token alice --name "CI deploy key"
uv run python manage.py create_api_token alice --access-level readonly
uv run python manage.py create_api_token alice --access-level staff
uv run python manage.py create_api_token bot --access-level auth   # mint+manage tokens
uv run python manage.py create_api_token alice --group "Blog writer"  # only what the group grants
```

| Argument | What it does |
|---|---|
| `username` (positional) | The user the token belongs to |
| `--name NAME` | Human-readable label (default: `"CLI Token"`) |
| `--access-level` | `readonly` / `staff` (default) / `auth` — see [`api-tokens.md`](api-tokens.md) |
| `--group NAME` | Limit the token to what this group grants; repeat for several. The user must be in it, unless a superuser |

Prints the raw key once to stdout — the only chance to capture it. Pipe to a secret manager.

#### `create_dev_superuser`

Create a development superuser from `DEV_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` env vars (defaults: `admin` / `admin` / `admin@example.com`). **Development only** — refuses to run if `DEBUG=False`.

```bash
uv run python manage.py create_dev_superuser
DEV_SUPERUSER_USERNAME=me DEV_SUPERUSER_PASSWORD=secret uv run python manage.py create_dev_superuser
```

Idempotent: skips if a user with that username already exists.

#### `ensure_superuser`

Production-safe sibling. Reads `DJANGO_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` and creates the superuser if it doesn't exist. Used by `docker-entrypoint.sh` for first-boot provisioning.

```bash
DJANGO_SUPERUSER_USERNAME=ops DJANGO_SUPERUSER_PASSWORD=$SECRET \
  DJANGO_SUPERUSER_EMAIL=ops@example.com \
  uv run python manage.py ensure_superuser
```

### Data

#### `backup_db`

Atomic SQLite backup with retention pruning. Uses the SQLite `.backup` API — safe to run against a live database (no locks, no missed writes).

```bash
uv run python manage.py backup_db                          # → backups/db-YYYYMMDDTHHMMSS.sqlite3
uv run python manage.py backup_db --keep 30                # prune all but the 30 most recent
uv run python manage.py backup_db --output /tmp/snap.db    # explicit destination
```

| Flag | What it does |
|---|---|
| `--keep N` | Keep only the N most recent backups; delete older ones |
| `--output PATH` | Override destination file path (default: `BACKUP_DIR` setting) |

The web admin at [`/smallstack/backups/`](database-backups.md) wraps this command — same logic, click instead of type.

#### `prune_activity`

Trim the `RequestLog` table to `ACTIVITY_MAX_ROWS` (default: 100k). Run on a schedule to keep the log bounded. The Activity dashboard surfaces a banner when pruning is overdue.

```bash
uv run python manage.py prune_activity
```

No flags — the cap is a setting (`ACTIVITY_MAX_ROWS`). For cron / deploy hooks.

> *Coming soon:* schedule this with the recurring `@scheduled` primitive; until then, wire it to system cron.

#### `log_capture`

Control what gets written to the `LogRecord` table — the database copy of your logs that makes a deployment debuggable when you can't reach its log stream (a container with no shell, a managed platform that swallows stdout).

```bash
uv run python manage.py log_capture status
uv run python manage.py log_capture start --level DEBUG --minutes 15 --note "checkout 500"
uv run python manage.py log_capture stop
```

| Flag | Default | Meaning |
|------|---------|---------|
| `--level` | `DEBUG` | Level to capture while the window is open (`start` only) |
| `--minutes` | `15` | Window duration, clamped to `TELEMETRY_MAX_CAPTURE_MINUTES` (`start` only) |
| `--note` | — | Why the window was opened; kept as an audit trail |

The baseline is WARNING (`TELEMETRY_LOG_LEVEL`), so routine INFO chatter is not stored. A capture window raises it for a fixed period and **closes itself** — nothing is left switched on by accident.

The window lives in the database, so every worker and container applies it within one poll interval (~5s). `status` also reports queue health: a non-zero `dropped` means the app logged faster than the database absorbed it — raise `TELEMETRY_LOG_QUEUE_SIZE` or capture at a higher level.

Records are readable at **`/smallstack/logs/`**, which also has the capture control — so the whole loop works without shell access. Each carries the `request_id` that produced it, so an `X-Request-ID` from a bug report pulls every line that request emitted.

> **If DEBUG shows nothing new:** the *logger*, not the handler, discarded it. A record must be created before any handler is consulted, and `apps` sits at INFO in production. `TELEMETRY_CAPTURE_LOGGERS` lists the loggers lowered during a window — add yours if it isn't under `apps`, `smallstack`, or `django.request`.

#### `prune_logs`

Retention for captured log records. Enforces an age window **and** a hard row cap, whichever binds first.

```bash
uv run python manage.py prune_logs
uv run python manage.py prune_logs --keep-days 3 --max-rows 5000
```

| Flag | Default | Meaning |
|------|---------|---------|
| `--keep-days` | `TELEMETRY_LOG_RETENTION_DAYS` (7) | Delete records older than this |
| `--max-rows` | `TELEMETRY_LOG_MAX_ROWS` (20000) | Hard cap; oldest beyond it are deleted |

Both limits exist because either alone fails somewhere: age alone won't survive an incident logging a million lines in ten minutes, and a row cap alone keeps stale records forever on a quiet deployment. Wired into `scripts/smallstack-cron` every 15 minutes.

### Background tasks

#### `db_worker`

Runs the background-task worker. This is SmallStack's version: it takes the same arguments as django-tasks-db's `db_worker` and replaces it. It adds a **worker heartbeat** row, fails tasks left `RUNNING` by dead workers (at startup and about once a minute), and marks the worker stopped on exit. `SMALLSTACK_TASKS_HEARTBEAT_ENABLED=False` makes it a plain pass-through. See [`background-tasks.md`](background-tasks.md).

```bash
uv run python manage.py db_worker --queue-name "*"
uv run python manage.py db_worker --queue-name email --worker-id mail-1
uv run python manage.py db_worker --batch        # drain the queue, then exit
```

| Flag | What it does |
|---|---|
| `--queue-name` | Comma-separated queues, or `*` for all |
| `--worker-id` | Stable **label** (≤ 64 chars). Safe to reuse across restarts — the worker appends a per-process token (`web#a1b2c3…`), so a restart can't hide a predecessor's abandoned task. Shipped defaults: `web` (inline worker in the Docker image), `dev` (`utils/dev_services.sh`), `worker` (the optional separate container in `config/deploy.yml`); override any of them with `SMALLSTACK_WORKER_ID`. Omit it entirely and the label is upstream's random 32-char id, which makes the heartbeat table unreadable |
| `--batch` | Exit when nothing is ready (cron / job runners) |
| `--reload` / `--no-reload` | Autoreload on code change (default: on under `DEBUG`) |
| `--max-tasks N` | Exit after N tasks |

#### `reap_tasks`

Runs one lost-task pass by hand. It fails `RUNNING` tasks whose worker stopped, went silent past `SMALLSTACK_TASKS_LOST_AFTER_SECONDS`, or never sent a heartbeat and started more than `SMALLSTACK_TASKS_ORPHAN_SECONDS` ago. It retries them if their `@retry_policy` allows, then sweeps for missed retries. Workers already do this about once a minute; use it to inspect, or when workers run with the heartbeat disabled.

```bash
uv run python manage.py reap_tasks --dry-run   # list what would be reaped
uv run python manage.py reap_tasks
```

### Monitoring

#### `heartbeat`

Run a single heartbeat check (DB connectivity + write/read) and record the result. Powers the `/status/` page and the SLA tracking. Schedule it externally (cron / systemd / Kamal) — a built-in recurring `@scheduled` primitive is **coming soon**.

```bash
uv run python manage.py heartbeat
uv run python manage.py heartbeat --reset-epoch
uv run python manage.py heartbeat --reset-epoch --reset-note "Restored from backup 2026-06-17"
```

| Flag | What it does |
|---|---|
| `--reset-epoch` | Reset the monitoring epoch to now (restarts uptime calculation). Use after a planned restore or migration. |
| `--reset-note NOTE` | Annotate the epoch reset with a reason. Surfaces on the status page. |

See [`uptime-monitoring.md`](uptime-monitoring.md) for cron setup.

#### `maintenance`

Open, close, or list maintenance windows — planned downtime that the status page
shows as "Under maintenance" (not "Down") and the SLA calculation excludes. Use it
for deploys, scripts, and AI/automation. (The staff SLA page has an equivalent form.)

```bash
uv run python manage.py maintenance open --minutes 15 --title "Deploy v1.2.3"
uv run python manage.py maintenance open --start "2026-07-01 02:00" --end "2026-07-01 03:00" --title "DB migration"
uv run python manage.py maintenance close                 # end active windows now (keeps the row)
uv run python manage.py maintenance close --delete-future # also drop not-yet-started windows
uv run python manage.py maintenance list --active --json
```

| Flag | What it does |
|---|---|
| `open` / `close` / `list` | Subcommand (required positional). |
| `--minutes N` | open: window starting now, lasting N minutes (bounded → self-heals). |
| `--start ISO --end ISO` | open: explicit bounds (naive times read in the project timezone). |
| `--title` / `--note` | open: window title (default "Maintenance") / optional note. |
| `--monitor KEY` | Monitor the window applies to (default `site`; e.g. `ep_<slug>`). |
| `--no-sla-exclude` | open: record the window but DON'T exclude it from SLA. |
| `--delete-future` | close: also delete windows that haven't started yet. |
| `--active` | list: only windows active right now. |
| `--json` | Machine-readable output (open/close/list). |

Shared helpers: `apps/heartbeat/maintenance.py`. Wire it into deploys with
`MAINTENANCE_ON_DEPLOY=true` in `.kamal/secrets` (see
[`status-monitors.md`](../../../docs/skills/status-monitors.md)).

### Search

#### `rebuild_search_index`

Rebuild the full-text search index for one or all indexed CRUDViews. Run after a bulk import, a change to searchable fields, or whenever the index drifts from the data.

```bash
uv run python manage.py rebuild_search_index                 # rebuild every indexed model
uv run python manage.py rebuild_search_index support.Ticket  # just one model
uv run python manage.py rebuild_search_index --all           # explicit "all"
```

| Argument | What it does |
|---|---|
| `target` (positional, optional) | Model label (e.g. `support.Ticket`). Omit to rebuild all. |
| `--all` | Rebuild every indexed model. |

Rows are indexed automatically on save via signals — you mainly need this for backfills and drift. For a periodic safety-net rebuild, run it on a schedule.

> *Coming soon:* schedule this with the recurring `@scheduled` primitive; until then, wire it to system cron.

#### `search_doctor`

Diagnose the search subsystem end-to-end — backend, indexed models, `search_fields`, and MCP-tool exposure. The search-side counterpart to `api_doctor` / `mcp_doctor`.

```bash
uv run python manage.py search_doctor
uv run python manage.py search_doctor --explain
uv run python manage.py search_doctor --audit
uv run python manage.py search_doctor --check-only   # CI gate
```

| Flag | What it does |
|---|---|
| `--json` | Machine-readable output. |
| `--check-only` | Exit non-zero if any check FAILs (for CI). |
| `--explain` | Dump every indexed model + its `search_fields` + the MCP tool name. |
| `--audit` | Access audit: every indexed CRUDView grouped by `search_access` level, plus a staff/auth/anonymous audience simulation. |

See [`search.md`](../../../docs/skills/search.md).

#### `webhook_doctor`

Diagnose the webhook surface end-to-end — outbound registry (which models have `enable_webhooks`), the webhook origin (WARN if `SITE_URL`/`SMALLSTACK_WEBHOOK_ORIGIN` is unset, degrading `resource.url` + S2S dedupe), endpoint URLs (SSRF/allowlist), stuck retries (is the delivery tick firing?), and inbound handler + verifier resolution. The webhook-side counterpart to `api_doctor` / `mcp_doctor` / `search_doctor`.

```bash
uv run python manage.py webhook_doctor              # full report
uv run python manage.py webhook_doctor --json
uv run python manage.py webhook_doctor --check-only # exit 1 on any FAIL (CI gate)
uv run python manage.py webhook_doctor --explain    # every enable_webhooks model + every @webhook_handler
```

Also reachable as `sc doctor webhook` (and part of `sc doctor all`). See [`webhooks.md`](../../../docs/skills/webhooks.md).

### Webhooks

#### `webhook`

Operational CLI for webhooks — the ops verbs the generic `sc` CRUD can't express. (Endpoint/receiver CRUD uses `sc ls/new/set/rm webhook`.) Also fronted by `sc webhook <sub>`.

```bash
uv run python manage.py webhook status                     # counts by delivery status + retry backlog
uv run python manage.py webhook list                       # endpoints with health (last status, fail-streak)
uv run python manage.py webhook test <endpoint-id|name>    # fire a signed test delivery
uv run python manage.py webhook deliveries --status dead --limit 20
uv run python manage.py webhook replay <delivery-id>       # re-send one past/dead delivery
uv run python manage.py webhook replay --status dead       # BULK: replay every dead delivery (dead-letter recovery)
     # scope with --endpoint <id|name>, --since <ISO>, --limit N
uv run python manage.py webhook pair --target <peer-inbound-url>   # link two SmallStacks (loop-safe S2S)
     # --one-way (endpoint only), --verify (probe the round-trip), --send-secret/--recv-secret/--secret, --events, --slug
uv run python manage.py webhook tick                       # run the retry tick once (interactive)
```

`pair` configures THIS instance's half of a two-way link and prints the mirror command to run on
the peer (secrets swapped). All subcommands accept `--json`.

**Select the extension seams** on an endpoint/receiver with the generic `sc set` (they're ordinary
writable fields): `--transform` / `--auth_scheme` on an endpoint, `--verifier` / `--challenge` on a
receiver. `is_paired` is read-only (set by `pair`). See [`webhooks.md`](../../../docs/skills/webhooks.md) → the four seams.

#### `run_due_deliveries`

The cron/systemd entry point for the webhook **retry tick** — re-enqueues deliveries whose backoff has elapsed. Pick exactly one trigger per deployment (this command, `POST /webhooks/tick/` on localhost, or fold `services.run_due_deliveries()` into the scheduler beat). The shipped `scripts/smallstack-cron` already POSTs `/webhooks/tick/` every minute — use this command only when you don't run that crontab.

```bash
* * * * * cd /app && uv run python manage.py run_due_deliveries
```

See [`webhooks.md`](../../../docs/skills/webhooks.md).

#### `sync_help_index`

Sync the help-article search index from the filesystem markdown (the bundled `/smallstack/help/` docs), so help content is findable in search. Run it after editing help articles. No-ops on a non-SQLite database or when there are zero articles.

```bash
uv run python manage.py sync_help_index
```

#### `skills_index`

Rebuild `docs/skills/index.json` from the skill tables in `docs/skills/README.md` — the README is the single
source of truth, the JSON is generated. Hand-curated `keywords` / `use_when` / `name` fields on existing
entries are carried forward; a `**(upstream repo only)**` or `**(forks / downstream)**` prefix on a row
description becomes a `scope` field.

A project built on SmallStack registers its *own* skills in `docs/skills/local.md` (same table format, never
shipped by upstream, so no merge conflicts); those entries land in the index tagged `"origin": "fork-local"`.

`--check` writes nothing and exits 1 if a skill file is registered in neither table, a row points at a missing file, or
the committed index is stale. `make lint` and the pre-commit hook run it in that mode, so an unregistered
skill can't silently stay out of the index agents consult. No-ops on a project with no `docs/skills/README.md`.

```bash
uv run python manage.py skills_index            # regenerate (same as `make skills-index`)
uv run python manage.py skills_index --check    # CI/lint mode
```

#### `brand_logos`

Write the SmallStack logo as SVG files, one set for each palette, into
`apps/smallstack/static/smallstack/brand/palettes/`: `logo-<palette>-{dark,light}.svg` (mark and name)
and `icon-<palette>-{dark,light}.svg` (the mark alone). Colours come from each palette's `--primary` in
`palettes.css`; the palette list comes from `palettes.yaml`. Run it after adding or retuning a palette.
Inside the app the stock logo needs no files: it is drawn live from the theme.

```bash
uv run python manage.py brand_logos            # write them
uv run python manage.py brand_logos --check    # exit 1 if any is out of date
```

### Visual / dev tooling

#### `screenshot_auth`

Generate a Playwright auth-state JSON for `shot-scraper`. Signs in as the dev superuser (`DEV_SUPERUSER_USERNAME`, default `admin`, created if missing), or with `--user` as another existing account, and writes the session cookie to stdout. Pipe to a file, pass to `shot-scraper --auth`.

```bash
uv run python manage.py screenshot_auth > /tmp/auth.json
uv run python manage.py screenshot_auth --user shots > /tmp/shots-auth.json
uv run python manage.py screenshot_auth --domain prod.example.com > /tmp/prod-auth.json

shot-scraper http://localhost:8005/smallstack/ \
  --auth /tmp/auth.json -o /tmp/dash.png --width 1440 \
  --javascript "new Promise(r => { const t = setInterval(() => { if (!document.querySelector('.dash-cell-loading')) { clearInterval(t); r(); } }, 100); setTimeout(r, 15000); })"   # the cards load after the page
```

| Flag | What it does |
|---|---|
| `--domain DOMAIN` | Cookie domain (default: `localhost`) — set when capturing prod |
| `--user USERNAME` | Sign in as this existing account instead of the dev superuser (never created): a role's view, or an account whose theme or palette is set for the shot |

See [`screenshot-workflow.md`](screenshot-workflow.md) for visual-verification recipes.

#### `template_hygiene`

List the inline `<script>` blocks, `on…=` handlers and `<style>` blocks in the project's templates, by file and line. The CSP's `script-src` has no `'unsafe-inline'`, so the browser blocks the first two. Run it to size the move to static files, or to see what the `'unsafe-inline'` stopgap still covers.

```bash
uv run python manage.py template_hygiene              # every offender
uv run python manage.py template_hygiene --summary    # counts per file
uv run python manage.py template_hygiene --check      # exit 1 while a script or handler is left
```

| Flag | What it does |
|---|---|
| `--summary` | Counts per file instead of every line |
| `--framework` | SmallStack's own templates only |
| `--check` | Exit 1 if any inline script or handler is found |

See [`templates.md`](../../../docs/skills/templates.md) ("Moving an existing project onto the policy").

---

## Make targets

Every target in the `Makefile`, grouped by purpose. Run `make help` (or just `make`) for the same list with one-liners.

### Setup

| Target | What it does |
|---|---|
| `make setup` | One-time: `uv sync`, migrate, create dev superuser, run check |
| `make help` | Display all targets (default) |

### Dev loop

| Target | What it does |
|---|---|
| `make run` | Start dev server on port 8005 (override: `PORT=8000 make run`) |
| `make services` | Run the worker + heartbeat locally (`utils/dev_services.sh`); `ARGS="--interval 5 --smoke"` to pass flags |
| `make migrate` | Apply pending migrations |
| `make migrations` | Create new migrations after model changes |
| `make shell` | Open `shell_plus` with auto-imports |
| `make superuser` | Create the dev superuser via `create_dev_superuser` |

### Quality

| Target | What it does |
|---|---|
| `make test` | Run pytest on every core (`PYTEST_WORKERS=0` for one process) |
| `make coverage` | Run tests with coverage: summary + `htmlcov/index.html` |
| `make lint` | Run ruff, then mypy, then the skill-index check (the full static gate) |
| `make skills-index` | Regenerate `docs/skills/index.json` from the README skill tables |
| `make lint-fix` | Run ruff with `--fix` (mypy has no autofix) |

### Diagnostics

| Target | What it does |
|---|---|
| `make mcp-doctor` | `manage.py mcp_doctor` — in-process MCP checks |
| `make mcp-test` | `manage.py mcp_smoke` — HTTP smoke against the running server |
| `make api-test` | `manage.py api_smoke` — HTTP smoke for `/api/*` |

### Data

| Target | What it does |
|---|---|
| `make backup` | `manage.py backup_db` |

### Static & Docker

| Target | What it does |
|---|---|
| `make collectstatic` | Gather static files (production prep) |
| `make docker-up` | Build + start Docker containers |
| `make docker-down` | Stop Docker containers |

### Deployment (Kamal)

| Target | What it does |
|---|---|
| `make deploy` | `kamal deploy` |
| `make logs` | `kamal app logs` |

### Tooling

| Target | What it does |
|---|---|
| `make screenshot-auth` | Wraps `manage.py screenshot_auth` → `/tmp/auth.json` |
| `make optimize-images` | `pngquant` over `static/` PNGs (requires `brew install pngquant`) |
| `make clean` | Remove `__pycache__/`, `.pyc`, test caches |

Full prose narrative for each target: [`make-commands.md`](make-commands.md).

---

## System tools

Tools you install once via `uv tool install`, available across all SmallStack projects.

### `shot-scraper`

Headless browser screenshots from the CLI. Used for visual verification of UI changes — see [`screenshot-workflow.md`](../docs/skills/screenshot-workflow.md).

```bash
uv tool install shot-scraper
shot-scraper install                                          # one-time Chromium download

# Basic screenshot
shot-scraper http://localhost:8005/ -o /tmp/home.png --width 1440

# Light mode (the Promise waits out the theme's 0.15s fade; without it the shot is half-dark)
shot-scraper http://localhost:8005/ -o /tmp/home-light.png \
  --width 1440 \
  --javascript "document.documentElement.setAttribute('data-theme','light'); new Promise(r => setTimeout(r, 400))"

# Authenticated (using screenshot_auth)
uv run python manage.py screenshot_auth > /tmp/auth.json
shot-scraper http://localhost:8005/smallstack/ \
  --auth /tmp/auth.json -o /tmp/dash.png \
  --javascript "new Promise(r => { const t = setInterval(() => { if (!document.querySelector('.dash-cell-loading')) { clearInterval(t); r(); } }, 100); setTimeout(r, 15000); })"   # a dashboard's cards load after the page

# Wait for animations
shot-scraper http://localhost:8005/ -o /tmp/home.png --wait 1500

# Specific element
shot-scraper http://localhost:8005/activity/ -s ".card:first-child" -o /tmp/card.png
```

### `ruff`

Already wired up via `make lint` / `make lint-fix`. Run directly when you want format + check:

```bash
uv run ruff check .                # lint
uv run ruff check --fix .          # lint + autofix imports & easy issues
uv run ruff format .               # format only
```

### `uv`

The project package manager. SmallStack assumes `uv ≥ 0.4`.

```bash
uv sync                            # install / update dependencies from uv.lock
uv run python manage.py <cmd>      # run any Python with the project's venv
uv tool install <tool>             # install a CLI tool globally (shot-scraper, etc.)
uv lock                            # regenerate the lock file after pyproject changes
```

---

## Exit codes worth knowing

| Code | Where |
|---|---|
| `0` | Success |
| `1` | Generic failure or `--check-only` saw a FAIL row |
| `2` | `api_smoke` / `mcp_smoke`: could not reach the server |
| `3` | `api_smoke`: HTTP error from the server |
| `4` | `api_smoke`: response shape was unexpected |

Useful in CI:

```bash
make lint && make test && uv run python manage.py api_doctor --check-only
```

---

## Related

- [`make-commands.md`](make-commands.md) — narrative tour of Make targets
- [`api-doctor.md`](api-doctor.md) — Health/Activity pages + decision tree
- [`mcp-admin.md`](mcp-admin.md) — MCP admin pages
- [`api-tokens.md`](api-tokens.md) — token mint/reveal/revoke
- [`uptime-monitoring.md`](uptime-monitoring.md) — heartbeat cron setup
- [`screenshot-workflow.md`](../docs/skills/screenshot-workflow.md) — visual verification recipes
- [`docs/skills/cli-tools.md`](../docs/skills/cli-tools.md) — AI-agent decision tree
