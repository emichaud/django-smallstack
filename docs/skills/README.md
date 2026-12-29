# AI Agent Skills

This directory contains reference documentation designed for AI agents (LLMs) working on this codebase. These "skill files" provide structured knowledge about the project's architecture, conventions, and patterns.

## Purpose

When an AI agent is asked to modify or extend this project, these files help it:

- Understand project conventions and patterns
- Follow existing code style and structure
- Make changes that integrate properly with the codebase
- Avoid common mistakes

## Available Skills

**This table is the source of truth.** `index.json` is generated from it — run `make skills-index` after adding or renaming a skill file. Every file in this directory needs a row here; `make lint` fails on an unregistered file, a row pointing at a missing file, or a stale `index.json`.

Rows marked **(upstream repo only)** describe the ritual for the `django-smallstack` repo itself and don't apply to a fork; rows marked **(forks / downstream)** are for projects built on top of it.

**Building on SmallStack?** Register *your own* skill files in `docs/skills/local.md` (same table format) instead of adding rows here. Upstream never ships that file, so your registrations don't conflict on the next `git pull upstream main`, and `make skills-index` folds them into `index.json` tagged `"origin": "fork-local"`.

| File | Description |
|------|-------------|
| [from-zero-to-running.md](from-zero-to-running.md) | **New project? Start here** — clone → local setup → first app → production, each phase with its verification command |
| [cli-tools.md](cli-tools.md) | **Start here for "is there a tool for X?"** — task → tool / failure → tool / tool → docs lookup tables |
| [modern-dark-theme.md](modern-dark-theme.md) | **Read before building any page** — canonical patterns, anti-patterns, variable list for the v0.9.x modern-dark theme |
| [accessibility.md](accessibility.md) | **Read before building any page/form/modal** — a11y primitives (`.sr-only`, `.skip-link`, `:focus-visible`, `trapFocus`), the rules, and the pre-"done" checklist (WCAG 2.1 AA) |
| [modify-palettes.md](modify-palettes.md) | **Change accent colors** — add a brand palette or tune one. The 4 wiring points (yaml/CSS/model+migration/`VALID_PALETTES`), color-science gotchas, verification |
| [branding.md](branding.md) | Brand assets — the `BRAND_*` logo/icon/favicon settings, sizes and formats, where upstream defaults vs. a downstream's own files live |
| [add-gold-theme.md](add-gold-theme.md) | Worked example of adding one palette (Gold) end to end — read `modify-palettes.md` first; this is the concrete walk-through, not the canonical guide |
| [search.md](search.md) | Add keyword search + MCP tool to a CRUDView (`enable_search = True`) — FTS5/PG-FTS backend dispatch, RAG via Claude Desktop |
| [datasets.md](datasets.md) | **Build a dashboard/report/chart UI** — the `@dataset` primitive: a named queryset surfaced as typed rows/columns (`schema()` → dimension/measure + filter widgets), `rows()`/`series()`, opt-in REST + MCP. Read before building anything that inspects a dataset to render pickers/charts |
| [dashboards.md](dashboards.md) | **KPIs, dashboards and KPI reports over datasets** — the `Metric` (a stored filter tree + aggregate → one value, thresholds, period-aware), grid dashboards (gridstack, lazy htmx cells, period bar, `register_component_type` for your own card types), reports (metrics × periods, CSV), `{% metric_card %}`, and the agent loop (`metric_preview` → `create_metric` → `dashboard_add_card` → `dashboard_snapshot`) |
| [card-types.md](card-types.md) | **Publish a dashboard card type** — the extension API: `register_component_type(ComponentType(...))` from `ready()`, every field, what `build` gets (`CellContext`) and the data helpers, rows links, `options_schema` types and your own editors, `validate` vs the shared checks, `media` + the `dashboards:card-drawn` event, what agents see, how to test. Read before adding a chart, gauge, table or any card design |
| [app-defaults.md](app-defaults.md) | **Ship dashboard defaults with your app** — metrics, saved cards, dashboards, reports, goal lists and playlists declared in `dashboard_defaults.py` (`register_defaults(Defaults(...))`), created and kept in step after every migrate; edited in place, never overwritten once changed (provenance + fingerprints), Reset to default, deleted ones stay deleted, `manage.py dashboard_defaults` |
| [calendar.md](calendar.md) | **Put anything with a date on a calendar** — the calendar protocol over `@dataset` (`@calendar_dataset` / `register_calendar`: start/end columns, title/status resolvers, access), the merged `/smallstack/calendar/` grid with saved views, the events + `.ics` API, MCP tools, the eleven bundled calendars, and **a calendar on any page** (`{% calendar_card %}`, the `calendar` dashboard card) |
| [django-apps.md](django-apps.md) | Creating apps, CRUDView management pages, title bar pattern |
| [crud-views.md](crud-views.md) | **The CRUDView reference** — the declarative class behind list/create/detail/update/delete: actions, config attributes, display protocol, related tabs, `get_list_queryset` |
| [explorer.md](explorer.md) | Model Explorer — the zero-code CRUD browser generated from existing `ModelAdmin` registrations; `explorer_displays`, dashboard widgets |
| [filtering-export.md](filtering-export.md) | Declarative search, filtering, and CSV/JSON export on a CRUDView + its REST layer |
| [building-a-user-facing-site.md](building-a-user-facing-site.md) | **Read for any non-staff user-facing surface** — LoginRequiredMixin + tenancy scoping + SearchAccess for end-user dashboards, "my X" lists, public catalogues |
| [templates.md](templates.md) | Template inheritance, blocks, includes, common patterns |
| [navigation.md](navigation.md) | The nav registry that drives both sidebar and topbar — zones, ordering, INSTALLED_APPS-driven entries |
| [admin-page-styling.md](admin-page-styling.md) | **Definitive UI reference**: buttons, cards, tables, stat cards, action cards, tabs, filter toggles, forms, modals, starter template |
| [components.md](components.md) | Quick-reference component catalog — the short form of `admin-page-styling.md` |
| [theming-system.md](theming-system.md) | CSS variables, palettes, dark mode |
| [adding-your-own-theme.md](adding-your-own-theme.md) | **Bring your own look** — mount Bootstrap / Tailwind / a bespoke base template *alongside* SmallStack's theme (for teams with an existing design system). Not for changing colors — that's `modify-palettes.md` |
| [theme-scenarios.md](theme-scenarios.md) | Three theme integration scenarios: public-only, user login, or build on SmallStack |
| [authentication.md](authentication.md) | Custom user model, auth views, protecting views |
| [user-management.md](user-management.md) | The staff-only User Manager — search, profiles, activity stats, timezone dashboard, email/password-reset configuration |
| [testing.md](testing.md) | **Read before writing tests** — pytest/locmem stack, patterns for email + multi-step auth flows + CRUDView + guardrails, regression guards, and the `form.is_valid()`/`DeleteView` gotchas |
| [manage-api-tokens.md](manage-api-tokens.md) | Pick the right token surface (/smallstack/tokens/, CLI, OAuth) by question; permissions matrix; reveal-once flow |
| [htmx-patterns.md](htmx-patterns.md) | htmx setup, CSRF, partials, dual-response views, OOB messages |
| [help-documentation.md](help-documentation.md) | Help system, sections, bundled SmallStack docs |
| [runbook-documents.md](runbook-documents.md) | **Read before writing to runbook docs any way but the UI** — versioned markdown documents via web, `service`, MCP, REST, CLI; FTS search, locking, retention, ownership, anti-patterns |
| [runbook-cli.md](runbook-cli.md) | The `manage.py runbook` / `rb` unix-style CLI for runbook pages — verbs, stdin piping, JSON, provenance, locking |
| [sc-cli.md](sc-cli.md) | The `manage.py sc` / `sc` framework CLI — generic CRUD over any CRUDView (`ls/get/describe/new/set/rm`) + ops verbs (`doctor/backup/token/status/index/commands`); same validation + audit as REST/MCP |
| [settings.md](settings.md) | Split settings, environment variables, feature flags |
| [timezones.md](timezones.md) | Timezone middleware, per-user timezone, localtime_tooltip tag |
| [background-tasks.md](background-tasks.md) | Django Tasks framework with django-tasks-db backend |
| [scheduler.md](scheduler.md) | **Recurring jobs** — the `@scheduled` decorator, the scheduler UI, cron/interval/once cadences, the tick, overlap/catch-up policies |
| [approvals.md](approvals.md) | **Human-in-the-loop approval gate** — `@approval_kind` + `request_approval()`, the decision console, eligibility rules (assignees/self-approval/staff), the callback + signal + webhook + poll reaction paths, expiry sweep |
| [notifications.md](notifications.md) | **In-app notifications** — the never-raising `notify()` service, the topbar bell + unread badge, the inbox, per-user REST, daily prune |
| [webhooks.md](webhooks.md) | **Webhooks** — a foundational integration surface: outbound event delivery (`enable_webhooks = True`) + inbound receivers (`@webhook_handler`), plus **four extension seams** (`@webhook_transform`/`@webhook_auth`/`@webhook_verifier`/`@webhook_challenge`) that make Zapier/n8n/Stripe/Slack/Event Grid plug-ins, first-class **SmallStack↔SmallStack** pairing (`sc webhook pair`, loop-safe), stable `event_id` dedupe, `Retry-After` + bulk dead-letter replay |
| [blog.md](blog.md) | **Blogs + newsletters** — per-user blog channels of markdown posts, a three-tier visibility ladder, per-blog RSS/Atom/JSON feeds, a double-opt-in newsletter with durable batched sending and RFC 8058 one-click unsubscribe, and runbook→blog publishing. Read before touching posts, subscribers or the send pipeline |
| [rss.md](rss.md) | **RSS/Atom feeds** — a *publishing* surface: subclass `Feed` over your own scoped queryset and `register_feed()` it (per-runtime-object feeds render through `render_feed` in your own view); enclosures/podcasts via `FeedItem(extra_kwargs=…)`. `enable_rss` was removed in v0.25.1 (migration recipe inside). Collect external feeds into a model with `register_feed_source` + the collector (`@scheduled` + `manage.py collect_feeds`). The blog and the status page are the references |
| [activity-tracking.md](activity-tracking.md) | HTTP request logging middleware and configuration |
| [logging-audit.md](logging-audit.md) | Logging configuration, audit trail, and **reading logs from a deployment you can't shell into** — JSON output with `request_id` correlation, DB-backed capture, the `/smallstack/logs/` staff viewer, time-boxed capture windows |
| [access-control.md](access-control.md) | **Read before adding a permission check or declaring a group** — Django groups + permissions as the one model, `register_group` (groups shipped in code, kept in step), every access change recorded to `AccessEvent` + the log + the account's history, the `/smallstack/access/` review (findings, per-user "why", exports), `register_check`, `acting_as` for directory syncs; REST at `/smallstack/api/access/`, MCP read tools + a membership proposal an approver decides, `manage.py access`; directory-managed groups (`directory_role`); periodic **access reviews** (attestation: frozen roster → decide → sign, immutable evidence); the **evidence pack** (`/smallstack/access/evidence/`: roster, matrix, changes, joiners, leavers, authentication, credentials, findings, reviews → CSV/ZIP/JSON/print, `access evidence`); the **review cadence** (a daily `@scheduled` tick opens the review when a quarter closes, stores the pack with its SHA-256, tells/reminds/escalates the attesters; signing stays human; the `access.review.signed` webhook event; stored packs, `access cadence`) |
| [directory-sso.md](directory-sso.md) | **Read before writing any SSO backend, middleware or claims hook** — put the app behind any identity provider or auth proxy and take group membership from it at sign-in, provider-neutral: the contract (a subject and a list of roles), `register_group(..., directory_role=)` / `map_directory_role`, three ways in — `TrustedProxyMiddleware` + a principal reader (presets: `apps.access.providers.headers` for oauth2-proxy/Pomerium style headers, `apps.access.providers.easyauth`), `apps.access.directory.sign_in_or_refuse` from your own OIDC/SAML library, `link_identity` for accounts you already have — email linking off by default, what sign-in does (`sync_roles` sets exactly the roles sent, `None` changes nothing, never superuser), worked examples (Entra + Easy Auth, oauth2-proxy + Okta, a hand-written OIDC callback, Google), `access directory-manifest`, the migration off hand-set groups |
| [screenshot-workflow.md](screenshot-workflow.md) | Visual verification with shot-scraper and screenshot_auth |
| [docker-deployment.md](docker-deployment.md) | Docker Compose setup, services, volumes |
| [kamal-deployment.md](kamal-deployment.md) | Kamal deployment configuration, VPS setup, SSL, commands |
| [development-workflow.md](development-workflow.md) | Branching, testing, coverage, documentation, commit style |
| [release-process.md](release-process.md) | **(upstream repo only)** Versioning, release checklist, GitHub releases — the ritual for cutting a SmallStack release from *this* repo. A fork that cuts its own releases should keep its own release doc and read `integration-workflow.md` instead |
| [integration-workflow.md](integration-workflow.md) | **(forks / downstream)** Pulling upstream SmallStack into a fork and redeploying — remote setup, the conflict-resolution table, post-merge verification |
| [adopting-smallstack.md](adopting-smallstack.md) | **(forks / downstream)** Moving an *existing* Django project onto SmallStack — a fresh clone (kept as `upstream`) with your apps migrated in one at a time: labels, migrations, sign-in, the CSP, users and data with natural keys, then which SmallStack tools to adopt. Not an overlay into your repo |
| [downstream-release-migration.md](downstream-release-migration.md) | **(forks / downstream)** Migrating a fork onto a new release — additive vs breaking changes, the false-test-result + removed-symbol traps, finding what each crossed version changes |
| [merge-0.12.0.md](merge-0.12.0.md) | **(forks / downstream)** **Merging the v0.12.0 release** into an older base — the `django-tables2` removal (BREAKING) plus the status-monitoring subsystem's integration points (surface toggles, route gating, the `views` autodiscover that moved to the core, INSTALLED_APPS, migrations) |
| [api-discovery.md](api-discovery.md) | API discovery endpoints: schema introspection, OpenAPI spec, OPTIONS metadata |
| [api.md](api.md) | **The REST API reference** — token auth, CRUD endpoints, FK expansion, date filtering, aggregation, serialization |
| [frontend-integration.md](frontend-integration.md) | SmallStack as a headless backend for React/Vue/Next/Svelte — token architecture, CORS, the full user lifecycle |
| [custom-api-endpoints.md](custom-api-endpoints.md) | Building non-CRUD API endpoints with the `@api_view` decorator |
| [api-doctor.md](api-doctor.md) | Debug API setup + threat signals via `/smallstack/api/` (Health + Activity) and `python manage.py api_doctor` |
| [dashboard-cards.md](dashboard-cards.md) | **The stat-card standard**: the `{% stat_card %}` tag, the global drill-down modal, and the `render_stat_list` helper for the metric tiles atop dashboard pages; `{% series_chart %}` for a themed chart of a series you computed |
| [dashboard-widgets.md](dashboard-widgets.md) | Dashboard widget protocol: `DashboardWidget` class, Explorer vs standalone registration, data layer, REST API |
| [status-monitors.md](status-monitors.md) | **The status/uptime monitoring standard**: register a `Service` + `Monitor` (cheap `check()`), the 3-tier taxonomy (Site / Site Monitors / External), the branded public `/status/` page (90-day timelines + maintenance calendar), per-monitor public flag + independent SLA/maintenance, the no-code Add-monitor wizard, and pluggable `Visualization` panels |
| [card-displays.md](card-displays.md) | Card grid displays: `CardDisplay` (key-value), `AvatarCardDisplay`, authoring new card variants |
| [calendar-displays.md](calendar-displays.md) | Month-grid calendar display: `CalendarDisplay` config, ranged vs single-date events, month navigation |
| [update-docs-and-skills.md](update-docs-and-skills.md) | File group map for updating docs/skills after code changes |

### MCP (Model Context Protocol)

| File | Description |
|------|-------------|
| [mcp/enable-mcp-for-a-model.md](mcp/enable-mcp-for-a-model.md) | Opt a CRUDView into MCP via `enable_mcp = True` |
| [mcp/end-user-tools.md](mcp/end-user-tools.md) | **Read for non-staff MCP** — `LoginRequiredMixin` + `get_list_queryset` tenancy + `search_access`/`search_visibility` so Alice's token sees only Alice's data |
| [mcp/write-a-custom-tool.md](mcp/write-a-custom-tool.md) | Add cross-cutting tools with the `@tool` decorator + `current_context()` |
| [mcp/add-a-write-tool.md](mcp/add-a-write-tool.md) | Expose create/update/delete via factory vs custom write tools |
| [mcp/connect-claude-desktop.md](mcp/connect-claude-desktop.md) | Connect Claude Desktop / Claude.ai Connectors UI to the server |
| [mcp/debug-mcp-failure.md](mcp/debug-mcp-failure.md) | Decision tree for diagnosing connector failures |
| [mcp/add-mcp-to-this-project.md](mcp/add-mcp-to-this-project.md) | Bootstrap MCP in a fresh / non-MCP-aware project |
| [mcp/extend-explorer-for-tokens.md](mcp/extend-explorer-for-tokens.md) | Surface APIToken management via Explorer |
| [mcp/mcp-admin-pages.md](mcp/mcp-admin-pages.md) | Use the `/smallstack/mcp/` Health / Tools / Activity admin pages from a debugging session |
| [mcp/build-mcp-solution.md](mcp/build-mcp-solution.md) | "User wants Claude to do X" → decision tree for CRUDView vs `@tool` + copy-pasteable patterns. Start here when designing new MCP features. |
| [mcp/verify-mcp.md](mcp/verify-mcp.md) | Consolidated verify checklist: doctor, --explain, make mcp-test, admin pages, dashboard widget, Claude Desktop — picks the right path per question |
| [mcp/configure-mcp.md](mcp/configure-mcp.md) | Scenario → `MCP_*` setting map: turn off OAuth, custom theme, kamal-proxy, multi-tenant, verbose logging, autodiscover |

### Database & PostgreSQL

| File | Description |
|------|-------------|
| [database.md](database.md) | Database overview — SQLite default + tuning (WAL/IMMEDIATE), backups, when to switch, SQLite→Postgres data migration |
| [postgres/setup-local.md](postgres/setup-local.md) | Switch a project to Postgres locally — Docker server, `psycopg` extra, `DATABASES` config, FTS auto-provision on migrate |
| [postgres/production.md](postgres/production.md) | Postgres in production — driver in the image, `DATABASE_URL`, `CONN_MAX_AGE`/PgBouncer, Kamal accessory, managed services, deploy-time search backfill, `pg_dump` backups (NOT `make backup`) |
| [postgres/testing.md](postgres/testing.md) | Run the suite on Postgres — `TEST_DB=postgres` switch, the `--extra postgres` gotcha (`make test` can't), expected skip deltas, CI matrix |
| [postgres/sqlite-vs-postgres.md](postgres/sqlite-vs-postgres.md) | **Read before search/migration/SQL work** — FTS self-provisioning, hyphen tokenization, `varchar` enforcement, query ordering, the "green on SQLite, red on Postgres" checklist |

## Usage

AI agents should read relevant skill files before making changes to the corresponding parts of the codebase. For example:

- **Before running ANY operational command** (diagnose, smoke-test, mint token, backup, screenshot, deploy) → read `cli-tools.md` first
- Before creating a new app → read `django-apps.md`
- Before creating templates → read `templates.md`
- Before building any admin/management page → read `admin-page-styling.md` (buttons, cards, tables, forms, etc.)
- **Before building ANY new page or component → read `modern-dark-theme.md` first** (the v0.9.x canonical patterns supersede earlier guides)
- Before adding a new color palette → read `modify-palettes.md`
- Before building a blog, a newsletter, or anything that publishes content to the public internet → read `blog.md`
- Before adding `enable_search = True` to a CRUDView (or building any search-shaped feature) → read `search.md`
- Before switching a project to PostgreSQL (local, production, or testing) → read `postgres/setup-local.md`, `postgres/production.md`, or `postgres/testing.md`
- **Before search / data-migration / raw-SQL work that must run on both engines → read `postgres/sqlite-vs-postgres.md`** (the SQLite-passes-Postgres-fails gotchas)
- Before modifying CSS/theming → read `theming-system.md` for the variable cascade, then `modern-dark-theme.md` for current patterns
- Before building a new page that should fit the SmallStack theme → read `modern-dark-theme.md` (the canonical patterns)
- Before adding a custom theme (Bootstrap, Tailwind, etc.) → read `adding-your-own-theme.md`
- Before deciding which theme approach to take → read `theme-scenarios.md`
- Before working with auth → read `authentication.md`
- Before answering an API-token question (mint, revoke, where to look) → read `manage-api-tokens.md`
- Before adding htmx interactions → read `htmx-patterns.md`
- Before adding a help page → read `help-documentation.md`
- Before changing settings → read `settings.md`
- Before adding background tasks → read `background-tasks.md`
- Before scheduling recurring work (`@scheduled`) → read `scheduler.md`
- Before gating anything on a human decision (an approval step, an AI-agent HITL gate) → read `approvals.md`
- Before surfacing an in-app "you should see this" message (bell/inbox) → read `notifications.md`
- Before working with activity tracking → read `activity-tracking.md`
- Before taking screenshots → read `screenshot-workflow.md`
- Before deploying with Docker → read `docker-deployment.md`
- Before deploying with Kamal → read `kamal-deployment.md`
- Before developing features → read `development-workflow.md`
- Before cutting a release **of this repo** → read `release-process.md` (upstream-only — if you're working in a fork, follow your own release doc)
- Before pulling upstream into downstream → read `integration-workflow.md`
- Before migrating a downstream across one or more releases → read `downstream-release-migration.md`
- Before integrating with the SmallStack API → read `api-discovery.md`
- Before building custom (non-CRUD) API endpoints → read `custom-api-endpoints.md`
- Before debugging an API setup, an empty Swagger, or a "weird traffic" report → read `api-doctor.md`
- Before building a KPI, a dashboard, a metrics report, or letting an agent build one → read `dashboards.md`
- Before publishing a card type of your own (a chart over a library, a gauge, a table, a navigation card) → read `card-types.md`
- Before shipping default metrics, dashboards or goal lists with an app → read `app-defaults.md`
- Before adding stat cards / metric tiles + drill-down modals to a dashboard page → read `dashboard-cards.md`
- Before adding dashboard widgets (the `/smallstack/` central dashboard data protocol) → read `dashboard-widgets.md`
- Before monitoring a subsystem's uptime/health (a `Service` + `Monitor`), exposing a health check on `/smallstack/status/`, or adding a status visualization → read `status-monitors.md`
- Before configuring or building card-grid list displays → read `card-displays.md`
- Before adding a month-grid calendar to a model → read `calendar-displays.md`
- Before putting due dates / expiries / windows on the shared calendar, or saving a calendar view → read `calendar.md`
- Before updating docs after code changes → read `update-docs-and-skills.md`
- **Before designing any MCP feature** → read `mcp/build-mcp-solution.md` (decision tree + patterns)
- Before exposing a CRUDView to AI clients → read `mcp/enable-mcp-for-a-model.md`
- Before adding a custom MCP tool → read `mcp/write-a-custom-tool.md`
- Before changing any `MCP_*` setting → read `mcp/configure-mcp.md`
- Before saying "MCP works" → read `mcp/verify-mcp.md`
- Before debugging an MCP failure → read `mcp/debug-mcp-failure.md`

## Common combinations

Multi-skill recipes for the headline use cases. Each row is "pick this combination, read these files in this order."

| Goal | Read in this order |
|---|---|
| **Model → web admin + REST + MCP + Search in one class** (the headline pipeline) | `crud-views.md` → `enable-mcp-for-a-model.md` → `search.md` → `api-discovery.md` |
| **End-user CRUD** (Alice signs in and sees only her stuff, on web + REST + MCP) | `building-a-user-facing-site.md` → `mcp/end-user-tools.md` → `crud-views.md` (for `get_list_queryset` + `can_update`/`can_delete`) |
| **Publish content to the internet** (a blog, a changelog, a newsletter — with feeds and an anonymous read API) | `blog.md` → `modern-dark-theme.md` → `rss.md` |
| **Public catalogue** (anonymous visitors can browse + search published rows) | `building-a-user-facing-site.md` (Recipe 4) → `search.md` (Inventory walkthrough, "Recipe 4") |
| **AI/RAG over a custom model** (Claude searches your tickets, finds rows, answers with citations) | `search.md` → `mcp/build-mcp-solution.md` → `mcp/enable-mcp-for-a-model.md` → `mcp/connect-claude-desktop.md` |
| **Both staff + end-user views of the same model** (operator console + customer portal on `Invoice`) | `crud-views.md` (two CRUDView classes on one model, different `url_base`) → `building-a-user-facing-site.md` (the user-facing class) → `search.md` ("Walkthrough: building an Inventory app") |
| **Custom non-CRUD tool** (a "send-email" or "regenerate-report" MCP/REST action) | `custom-api-endpoints.md` (for REST) → `mcp/write-a-custom-tool.md` (for MCP) → `mcp/enable-mcp-for-a-model.md` (for the auth model) |
| **OAuth-issued tokens via the Connectors UI** (Claude Desktop calling your CRUDView) | `mcp/connect-claude-desktop.md` → `mcp/enable-mcp-for-a-model.md` → `mcp/verify-mcp.md` |
| **Theme-correct page across all six palettes** (your custom landing page that doesn't break on `orange`) | `modern-dark-theme.md` → `screenshot-workflow.md` (for the palette-cycle verification) |
| **Add clickable metric tiles + drill-down modals** (the stat cards atop an app's own dashboard page) | `dashboard-cards.md` → `htmx-patterns.md` (for the partial-response endpoint) |
| **Add a per-model dashboard widget** (a tile on the central `/smallstack/` dashboard that summarises your data) | `dashboard-widgets.md` → `crud-views.md` (for `get_list_queryset` if the widget should respect tenancy) |
| **Monitor a subsystem's uptime/health** (a `Service` + `Monitor` on `/smallstack/status/`, or a new status chart) | `status-monitors.md` → `modern-dark-theme.md` (for visualization partial colors) |
| **Recurring/scheduled job** (`@scheduled` decorator or the scheduler UI; cron/interval/once) | `scheduler.md` |
| **Human approval before an action** (publish gate, refund sign-off, AI agent files → human decides → app reacts) | `approvals.md` → `notifications.md` (how approvers hear about it) → `webhooks.md` (remote reaction) |
| **Notify an external system when data changes** (outbound webhook — Slack/Zapier/a microservice on model create/update/delete; shape the payload with `@webhook_transform`) | `webhooks.md` → `crud-views.md` (for `enable_webhooks` alongside the other flags) |
| **Receive events from an external system** (inbound webhook — Stripe/GitHub POST; verify with `@webhook_verifier`, handshake with `@webhook_challenge`) | `webhooks.md` (the `@webhook_handler` + seam half) |
| **Link two SmallStacks** (loop-safe two-way event flow between instances) | `webhooks.md` → the SmallStack↔SmallStack `sc webhook pair` section |

If a goal isn't covered here yet, the canonical decision tree is in `mcp/build-mcp-solution.md` for AI-touching features, or `from-zero-to-running.md` for project-shape questions.

## For Humans

These files are also useful for developers new to the project. They provide quick references for:

- Understanding how different systems work
- Following established patterns
- Finding the right files to modify

## Contributing

When adding a skill file, register it in the same commit:

1. Add it to the table above — or to `local.md` if this is a fork's own skill rather than an upstream one (file + one-line description).
2. Run `make skills-index` to regenerate `index.json`.
3. If it only applies upstream or only to forks, prefix the description with **(upstream repo only)** or **(forks / downstream)** — the generator turns that into a `scope` field agents can read.

`make lint` enforces steps 1–2, so an unregistered skill can't quietly go missing from the index agents consult.

A skill file documents:

- File locations and structure
- Key concepts and patterns
- Step-by-step procedures
- Configuration options
- Best practices
