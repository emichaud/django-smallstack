# Upgrading SmallStack

Breaking changes and the migration steps for each. Any project built on SmallStack should
read the section for every version it crosses when pulling upstream.

Most releases are non-breaking patch/minor bumps and won't appear here. If a release isn't
listed, no downstream migration is required.

---

## v0.43.0 — scoped writes judged as the writer, one JSON error envelope, stricter MCP OAuth, values Postgres refuses stopped at the boundary

The CHANGELOG's *Upgrading from 0.42.0* says the same in brief. Four migrations: two add a column
with a database default, so the release still serving keeps writing (`activity 0008`, `smallstack_dashboards 0019`), one adds a table
(`smallstack_dashboards 0020`, `RenamedSlug`) and one only moves a default (`smallstack_blog 0003`):
run `make migrate`. No `INSTALLED_APPS` changes; three new middleware lines (see *Every JSON error carries
`{"error": …}`*, *A NUL character anywhere in a request is a 400* and *Saving a framework model checks what the
database can store* below, if your settings list `MIDDLEWARE` themselves). Claude.ai, Claude Desktop, Claude Code and the MCP SDKs already behave
the OAuth way; only a hand-written OAuth client or test is affected there.

**A NUL character anywhere in a request is a 400**
- *Who is affected:* clients that sent a `\x00` in a path, query parameter, form field or JSON string (SQLite stored or searched it; Postgres answered 500), and forks that keep their own `MIDDLEWARE` list.
- `NulRefusalMiddleware` refuses it before the view: `400` with `{"error": {"code": "invalid_argument", …}}` on an API route (or for a token / `Accept: application/json` client), the 400 page otherwise. JSON sent as a string (a JSON field's text) is looked into. A cookie holding one is dropped. MCP refuses a NUL in a tool argument as a tool error `invalid_argument` and in another method's params as `-32602`. File uploads aren't checked. A view that refuses NUL itself in another protocol's shape (the MCP endpoint, the OAuth endpoints) is marked with `apps.smallstack.nul_guard.checks_own_nul`.
- *Migration:* none for clients that send text. A fork with its own `MIDDLEWARE` adds `"apps.smallstack.nul_guard.NulRefusalMiddleware"` right after `RequestIDMiddleware`.

**Saving a framework model checks what the database can store**
- *Who is affected:* code and tests that save a framework model (blog, dashboards, runbook, webhooks, access groups, …) with a value longer than its `CharField` or holding a NUL, and code that stores control or bidi characters in a framework display name.
- A `pre_save` check (`apps.smallstack.storable`) raises `ValidationError({field: [...]})` for an over-long `CharField` or a NUL in a text or JSON field, on every engine; SQLite used to store them. A `name`, `title`, `display_name` or `label` `CharField` holding a control or invisible format character is stored cleaned (`clean_display_text`; the zero-width joiners are kept). A `ValidationError` or `DataError` that reaches the top of a request answers 400 (`UnstorableValueMiddleware`), never the database's message. Your own models aren't checked unless you call `check_storable(self)` in `save()` or connect `check_storable_on_save` to their `pre_save`.
- *Migration:* trim or validate the value before saving (the field's `max_length` is the limit). A fork with its own `MIDDLEWARE` adds `"apps.smallstack.storable.UnstorableValueMiddleware"` after `NulRefusalMiddleware`.

**An MCP tool's unexpected exception no longer carries the exception's text**
- *Who is affected:* clients or tests that read the `-32603` message (`Tool <name> raised: <Class>: <text>`).
- It is now `Tool <name> failed with an internal error (<Class>); request id <id>`; the server log has the traceback under that id. A `DataError` or a `ValueError` from a tool is a refusal, `invalid_argument`, not `-32603`; a model `ValidationError`'s message names its fields.
- *Migration:* match the class name, or look the request id up in the log.

**A scoped write is judged as the person making it, not the row's maker**
- *Who is affected:* projects that use dataset scopes (`set_scope_policy`) and save owned rows
  (metrics, dashboards, goal lists, reports, playlists) on someone else's behalf inside a request.
- During a request the signed-in user (the token's owner on REST and MCP, the form's `user`) is
  the "writer" whose scopes `full_clean` checks. A shell, a seed command or a job with no request
  still uses the row's owner, else its `created_by`.
- *Migration:* code that relied on the maker's scopes wraps the save in
  `with scopes.writing_as(None):` (or `writing_as(user)` to name someone).

**Scope refusals are keyed `__all__`**
- *Who is affected:* code or tests that catch a scope refusal from `OwnedModel.full_clean`.
- It is now `ValidationError({"__all__": […]})` rather than a plain `ValidationError("…")`, so
  `exc.message_dict` works. `exc.messages` is unchanged.
- *Migration:* a test that matched `str(exc)` matches `exc.messages` instead.

**MCP OAuth `/token` needs the `client_id` the code was issued to**
- *Who is affected:* scripts and tests that exchange an authorization code by posting only `code`,
  `code_verifier` and `redirect_uri`.
- A code exchange without `client_id` is now `400 invalid_request`, and one with another client's
  `client_id` is `400 invalid_grant` (RFC 6749 §4.1.3).
- *Migration:* post `client_id` (the one returned by dynamic client registration) with the code.

**MCP OAuth refuses a `redirect_uri` with `user@`, a `#fragment`, a backslash, or a space or control character**
- *Who is affected:* clients sending such a `redirect_uri`, whatever the scheme. No known client does.
- `/authorize` and the consent POST answer `400 invalid_request` (and registration
  `400 invalid_redirect_uri`, below). The URI is checked exactly as it is redirected to, and the
  consent page's CSP and shown destination come from its validated host.
- *Migration:* use a plain `scheme://host[:port]/path` (or `claude://…`) redirect URI.

**MCP OAuth registration checks each `redirect_uri` as `/authorize` does**
- *Who is affected:* scripts and tests that register through `/mcp/oauth/register` with a
  placeholder or non-loopback `http` redirect URI, or post a body that isn't a JSON object.
- Registration stores nothing, but now refuses any `redirect_uri` that `/authorize` would refuse
  with `400 invalid_redirect_uri` (RFC 7591 §3.2.2), and `redirect_uris` that isn't a list of
  strings the same way. A body that isn't a JSON object, or a `client_name` that isn't a string,
  is `400 invalid_client_metadata`. Leaving out `redirect_uris` is still accepted.
- *Migration:* register the redirect URI the client will send to `/authorize`.

**MCP OAuth refuses a `code_challenge` that isn't an S256 challenge**
- *Who is affected:* scripts and tests that drive `/mcp/oauth/authorize` with a placeholder
  challenge (`abc`, `x`) because they never redeem the code.
- `/authorize` and the consent POST answer `400 invalid_request` unless `code_challenge` is exactly
  43 base64url characters (RFC 7636 §4.2) and the method is `S256`. No verifier can match anything
  else, so such a code was never redeemable.
- *Migration:* send `base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")`.

**Accent text takes `--primary-text`, not `--primary`**
- *Who is affected:* projects with their own CSS or templates that draw text in the accent
  (`color: var(--primary)`, the pattern the theme skill showed until now), and custom palettes.
- `--primary` stays the accent **fill** (buttons, bars, borders, focus rings). The new
  `--primary-text` is the accent as **text**: it follows `--primary`, and orange and gold light and
  blue and purple dark set a tone that reaches 4.5:1 there (`color: var(--primary)` is 3.8:1 on
  orange light). Two hover tokens come with it: `--primary-text-hover` (a link's `:hover` colour)
  and `--btn-primary-hover-bg` (a solid primary button's hover fill, behind `--btn-primary-fg`).
  Both follow `--primary-hover`, so a palette that doesn't set them looks as before.
- `apps/smallstack/tests/test_accent_text_contrast.py` fails on `color: var(--primary)` only in
  SmallStack's own files (the apps in `template_hygiene.FRAMEWORK_APPS`, `templates/email`,
  `templates/legal`, `static/smallstack`). Your own apps, `apps/website`, `templates/website` and
  `static/website` aren't scanned, so nothing goes red on merge; a new app of yours is yours too
  unless you add it to `FRAMEWORK_APPS`. Its token tests do read `palettes.css`, so a palette you
  added there must pass them.
- *Migration:* optional but recommended:
  `grep -rniE "(^|[^-a-z])color['\"]?\s*[:=]\s*['\"]?\s*var\(\s*--primary\s*[,)]" apps templates static`
  (it catches `color:var(--primary)`, `style.color = 'var(--primary)'` and a Python
  `"color": "var(--primary)"` too) and change each hit to `var(--primary-text)`. A `:hover` on text
  that rests at `--primary-text` or `--link-color` takes `var(--primary-text-hover)`, never
  `--primary-hover` or `--primary-text`; remember that an `<a>` rests at `--link-color` whatever its
  one-class rule says, because the global `a:link` outranks it. A custom palette whose accent is
  under 4.5:1 as text sets `--primary-text`, and if its `--primary-hover` is one of its resting
  tones, `--primary-text-hover` and `--link-hover` a clear step further; see
  `docs/skills/modify-palettes.md`.

**Derived blog excerpts are plain text; `blog_rerender` re-derives the stored ones.**
- *Who is affected:* blogs with posts whose excerpt was left blank, so SmallStack derived and
  stored it from the body; and code that relied on that excerpt keeping its markdown.
- A new or edited post's derived excerpt is the first paragraph as it renders, not its source.
  Stored excerpts are not touched by `migrate`; the blog's `RENDERER_VERSION` is now 2 (migration
  `smallstack_blog.0003` only moves the column's default), so they show as stale.
- *Migration:* run `uv run python manage.py blog_rerender` (`--dry-run` first says how many). It
  re-renders each older post through the service, so the search index and webhooks see the new
  excerpt; an excerpt that is exactly what the old rule derived is replaced, and one an author
  wrote is kept as written.

**`.env` sets the REST API and login-token settings**
- *Who is affected:* projects whose `.env` sets `SMALLSTACK_API_PREFIX`,
  `SMALLSTACK_API_REGISTER_ENABLED`, `SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS`,
  `SMALLSTACK_LOGIN_TOKEN_MAX_HOURS` or `SMALLSTACK_LOGIN_TOKENS_PER_USER`.
- `config/settings/smallstack.py` now reads them from the environment (defaults `api/`, off, 24,
  168, 10). Before, no settings file read them, so a value in `.env` was ignored and the default
  applied; now it applies.
- *Migration:* check those lines in `.env` say what you want (`.env.example` lists them). A project
  that sets them in its own settings file after `smallstack.py` is unaffected.

**A derived blog excerpt follows the body when it is edited**
- *Who is affected:* blogs whose posts had a derived (left blank) excerpt.
- An edit re-derives an excerpt that is exactly what the body before the edit derived, on every
  edit path (Studio, console, REST, MCP, runbook sync). One an author wrote is kept, unless it is
  word for word the old body's first paragraph.
- *Migration:* none. Code that calls `render_body(post)` after saving the new body passes
  `previous_body=` (the CRUD `on_form_valid` does), else the stored row is read as the old body.

**The title band's content stops where the page body does**
- *Who is affected:* projects that widened the page body with their own
  `.content-wrapper { max-width: … }` (or `none`) and use `.page-header-bleed`.
- The band's background still runs the full width, but its padding now ends its title and
  actions at `--content-max-width` (1200px, set on `.main-content`), the body's width. With only
  the wrapper widened, the band's buttons would sit left of the body's edge.
- *Migration:* set the variable instead: `.main-content { --content-max-width: 1440px; }`
  (or `100%` for no cap). `.content-wrapper` and the band both read it.

**Two new columns: `RequestLog.reads_log` and `Metric.empty_as_no_data`**
- *Who is affected:* every project (two migrations).
- `activity 0008` adds `RequestLog.reads_log` (default false); `smallstack_dashboards 0019` adds
  `Metric.empty_as_no_data` (default false, so every metric reads as before).
- *Migration:* `make migrate`. A fork with its own migration after `smallstack_dashboards 0018`
  or `activity 0007` merges them (`makemigrations --merge`).

**A percentage's change reads in points, and every comparison carries `by`**
- *Who is affected:* clients that parse a comparison's `text` (`comparison` on `metric_value`,
  `GET dashboards/api/metrics/<key>/value/`, a goal row's `change`) or tests that compare the whole
  dict.
- A metric (or card) shown as Percent now changes in points: 2.8% → 3.4% is `"0.6 pts vs last
  week"`, not `"21% vs last week"`. Every comparison dict gains `"by": "points" | "percent"`.
- *Migration:* read `by` rather than parsing `text`; a test that matched `{"dir", "text"}` exactly
  adds `"by"`.

**The requests dataset leaves out the requests that read it**
- *Who is affected:* metrics, cards, goals and reports over `smallstack_requests`, and code or tests
  that expected a request reading that dataset to be counted in it.
- A request that reads `smallstack_requests` (a page, REST or MCP call evaluating a metric over it)
  is logged with `RequestLog.reads_log=True` and left out of the dataset. The Activity pages and the
  admin still list it. Counts over the dataset fall by those reads.
- *Migration:* none. A test that relied on its own page load appearing in a requests card creates a
  `RequestLog` row instead.

**A metric change that would break a rate on it is refused**
- *Who is affected:* code that edits a metric another metric divides by or into (a rate's part).
- `Metric.clean()` refuses clearing or setting `period_field` against the rate's other part,
  changing the part's `key`, making it a `rate`, or making it personal under a shared rate, naming
  the rate. A rate already broken doesn't block other edits.
- *Migration:* change or delete the rate first. A test that broke a rate on purpose to check its
  error updates the part with `Metric.objects.filter(...).update(...)`.

**The OpenAPI schema describes reads and writes separately**
- *Who is affected:* clients generated from `/api/schema/openapi.json` (openapi-generator, orval, openapi-typescript…).
- `components.schemas.<Model>` is now the response shape: an FK in the view's `api_expand_fields` (the dashboards' `owner` and `created_by`) is an object `{"id", "name"}`, as responses always carried it; a NULL column or an empty file is `nullable`; a property such as a dashboard's `sharing` is any JSON rather than "string"; and nothing is `required`. Request bodies reference the new `<Model>Input` (the form's fields, FKs as ids, its `required` list).
- *Migration:* regenerate the client. Code that read `owner` as a number reads `owner.id`; code that built a request from the `<Model>` type uses `<Model>Input`.

**REST lists refuse what they used to ignore**
- *Who is affected:* REST clients that sent a list parameter the API doesn't spell that way and got the default answer.
- `?sort=`, `?sort_by=`, `?order=`, `?order_by=`, `?orderby=` (use `ordering`), `?per_page=`, `?perpage=`, `?pagesize=`, `?pageSize=` (use `page_size`), `?page_number=` (use `page`) and `?query=` (use `q`) are a `400` naming the right one, unless the list has a filter field of that name. A search (`?q=` or `?search=`) on a list with no `search_fields` is a `400` too. `?search=` is now the same as `?q=`, and `?limit=` the same as `?page_size=` (as the MCP `list_*` tools spell it; `page_size` wins if both are sent), on the CRUD lists and `/api/auth/users/`. A client that sent `?limit=` and got the default page now gets the page it asked for.
- *Migration:* send the parameter the error names. A client that passed `?q=` to every list whatever it supports sends it only where the OpenAPI schema lists `q`.

**Every JSON error carries `{"error": {"code", "message"}}`**
- *Who is affected:* clients of the routes that answered `{"error": "<sentence>"}`: the dashboards JSON routes (`/smallstack/dashboards/api/…`), the datasets, calendar and runbook JSON routes, the webhooks secret routes and the CRUD bulk-action endpoints; and projects whose own views return JSON errors.
- Every JSON response with status 400 or more now has `error: {"code", "message", …}` (`ErrorEnvelopeMiddleware`, added to `MIDDLEWARE` in `config/settings/base.py`). `code` is one of `invalid_argument`, `validation_error`, `not_authenticated`, `not_permitted`, `not_found`, `method_not_allowed`, `conflict`, `rate_limited`, `unsupported`, `internal_error`; a bad form adds `fields`, and `problems` / `retry_after(_seconds)` are copied in. The older keys stay this release: `errors` (`{"__all__": [...]}` or per field) is kept where it was and added where it wasn't, and a top-level `code` is kept. An API client (token or `Accept: application/json`) on an unknown `…/api/…` path, on an API route's unknown key (the datasets routes, `/smallstack/datasets/<key>/…`, too), or with a method the route doesn't take, gets the envelope instead of HTML or an empty 405. MCP tool refusals were already `{"error": {"code", "message"}}`; a tool's bare-string refusal is now wrapped the same way, and JSON-RPC errors add `error.data = {"code", "message"}`.
- *Migration:* where you read `body.error` as a string, read `body.error.message` (a shim that works on both sides of the upgrade: `typeof e === "string" ? e : e && e.message`). A fork that keeps its own `MIDDLEWARE` list adds `"apps.smallstack.error_envelope.ErrorEnvelopeMiddleware"` below the compression middleware. A view of yours whose JSON error body follows another standard (like OAuth's `error_description`, which is left alone) and must not gain these keys answers under `/mcp` or `/.well-known/`, or with a body holding `jsonrpc` or `error_description`.

**The public blog JSON and a blog's feeds are `Cache-Control: private` to a signed-in reader**
- *Who is affected:* projects with a CDN or shared cache in front of `/blog/` that relied on caching signed-in readers' JSON or feed answers.
- `/blog/api/…` and `/blog/<slug>/feed.(rss|atom|json)` answered `public` to everyone, members and private blogs included (safe only where the cache honours `Vary: Cookie`). A signed-in reader now gets `private, max-age=60` (`300` for feeds); an anonymous one still gets `public`.
- *Migration:* none. A cache that only stores `public` answers now stores anonymous traffic only, which is all it could share safely.

**A hand-written image-only link in prose takes `class="media-link"`**
- *Who is affected:* templates that write an `<a><img></a>` by hand inside `.markdown-body` or `.runbook-content`.
- The hover-underline exemption was `a:has(> img:only-child)`, which also caught links with text; it is now the `.media-link` class. The markdown renderers add it to image-only links, raw-HTML ones in help pages included, so markdown needs nothing.
- *Migration:* add `class="media-link"` to such a link in your own template, or it underlines on hover.

**While viewing as someone, a session write to an API route is a JSON 403**
- *Who is affected:* front-end code that posts to an API route with the session (no token) and handled view-as's refusal by following the redirect.
- A write view-as refuses on a route marked `authorization.api_route` (`/smallstack/api/…`, the dashboards, datasets and calendar JSON routes, `/mcp`), whatever its path and `Accept`, is now `403` with `{"error": {"code": "not_permitted", "message": "You're viewing as …"}}`, not a 302 to the `Referer`. HTML form posts are unchanged.
- *Migration:* none; treat a 403 as the refusal it is.

**MCP OAuth and the login `client` refuse invisible format characters; registration refuses control characters in `client_name`**
- *Who is affected:* scripts or tests that send a zero-width or other format character (Unicode category Cf: U+200B-U+200D, U+2060, U+FEFF, U+00AD, the tag characters) in an OAuth parameter or a login `client`, or a control character in a registered `client_name`. No known client does.
- `/authorize`, the consent POST and `/token` answer `400 invalid_request` "<name> must not contain control characters", `POST /api/auth/token/` `400` "client must not contain control characters", and `/mcp/oauth/register` `400 invalid_client_metadata`.
- *Migration:* send plain values.

**A directory display name is cleaned before it is stored**
- *Who is affected:* projects signing in through a proxy or Easy Auth whose names carry control or format characters, or non-ASCII names sent as UTF-8 in a plain header.
- `resolve_identity` drops control and format characters (keeping the zero-width joiner and non-joiner), makes runs of space one and caps the name at 150 characters; the plain-headers reader reads the name header as UTF-8 when its bytes are UTF-8, else as latin-1. Names already stored are left as they are until the next sign-in refreshes `DirectoryIdentity.display_name` (a profile display name is only filled when empty).
- *Migration:* none.

**A list with ties pages in primary-key order among them**
- *Who is affected:* clients and tests that read rows which tie on the sort (`?ordering=status`, a `Meta.ordering = ["name"]` with repeated names) and assumed one order among them.
- Every paged or sorted list now orders by its sort and then by the primary key (`-pk` when the first term is descending), through `apps.smallstack.pagination.total_order`. Before, Postgres was free to return tied rows in a different order for each page's query, so paging repeated some rows and skipped others; SQLite hid it. Your own `ListView` gets the same with `paginator_class = TotalOrderPaginator`.
- *Migration:* none; a test that pinned the order of tied rows sorts by the key it means.

**`migration_doctor` counts only `db_default` as a lasting default**
- *Who is affected:* deploy gates that run `migration_doctor --strict` over migrations adding a NOT NULL column with `default=` but no `db_default`.
- Such an `AddField` used to pass; it is now the warning "Adds <model>.<field> as NOT NULL with no lasting default", because Django sets the default only to fill the existing rows and drops it from the column, so the release still serving during the deploy inserts NULL and fails.
- *Migration:* add `db_default=` beside `default=` (`models.BooleanField(default=False, db_default=False)`) in the model and the unreleased migration, or add the column nullable first.

**Postgres search ignores accents; `migrate` creates the `unaccent` extension**
- *Who is affected:* projects on Postgres with search-enabled models.
- At the first `migrate` after the upgrade the search backend creates the `unaccent` extension (trusted since Postgres 13: the role that owns the database may) and the `smallstack_unaccent` configuration, then re-indexes every search column once (one `UPDATE` per table). Queries match vectors built either way, so nothing stops matching in between. A role that can't create the extension (a managed Postgres without the contrib module, no `CREATE` on the database) logs "search stays accent-sensitive" and keeps `english`.
- *Migration:* none. To get accent folding where the warning appears, run `CREATE EXTENSION unaccent;` as a superuser and `migrate` again.

**MCP OAuth `/authorize` refuses a `response_type` other than `code`**
- *Who is affected:* a hand-written OAuth client or test that sends `response_type` other than `code`. No known MCP client does.
- `GET /mcp/oauth/authorize` answers `400 {"error": "unsupported_response_type"}` for any `response_type` other than exactly `code`. Without the parameter it is served as before.
- *Migration:* send `response_type=code`.

**`DATABASE_URL` switches the development database**
- *Who is affected:* projects whose development environment or `.env` already sets `DATABASE_URL` for something else (it now selects the dev database), and anyone who edited `development.py` to use Postgres.
- `development.py` uses `DATABASE_URL` when it is set and not empty; `postgres://`, `postgresql://` and `sqlite:///` are read, anything else stops startup with a message. Production settings are unchanged.
- *Migration:* none for most. If `DATABASE_URL` in your dev environment names another database, unset it there; a hand-edited Postgres block in `development.py` can go in favour of the variable.

---

## v0.42.0 — API tokens limited to groups, a declared measure's decimal places

The CHANGELOG's *Upgrading from 0.41.0* says the same in brief. No settings or `INSTALLED_APPS`
changes. Existing tokens keep exactly the access they had; only a token minted "Only what these
groups allow" is limited. Measures and metrics read as before unless a project opts in to decimals.

**A project with its own User model adds `TokenLimitedUserMixin`**
- *Who is affected:* projects whose `AUTH_USER_MODEL` isn't SmallStack's `accounts.User`.
- A limited token holds its owner's *instance* to the token's groups by overriding `has_perm` and
  its relatives, so the User model has to carry `apps.smallstack.token_groups.TokenLimitedUserMixin`.
  Without it a limited token can't be held, so it is refused on every surface (REST, MCP), and the
  OAuth consent page doesn't offer the group choice. Ordinary tokens and sessions are unaffected.
- *Migration:* make it the first base, ahead of `PermissionsMixin`:
  `class User(TokenLimitedUserMixin, AbstractBaseUser, PermissionsMixin):`. No database change.

**`make migrate` adds token groups and ten new groups**
- *Who is affected:* every project.
- `smallstack.0011` adds `APIToken.group_limited` (default off) and `APIToken.groups`. `migrate`
  also creates the bundled groups, one per job, with no members: Blog writer, Blog publisher,
  Runbook reader, Runbook editor, Dashboard viewer, Dashboard builder, Metric recorder, Webhook
  operator, Event editor, Approval requester. They appear under *Groups with no members* on the
  Access pages until someone is put in one or a token carries one.
- *Migration:* run `make migrate`. A test that counts groups, or lists every group's name, sees ten
  more. A project that already has a group with one of these names keeps it, but the sync adds
  the declared permissions to it (keeping any it had), so its members gain them: rename such a
  group before migrating if it means something else.

**A new access finding: Staff API tokens not limited to groups**
- *Who is affected:* projects that read the findings (the Access page, `manage.py access findings`,
  the evidence pack, an attestation) and have staff-level tokens.
- `unlimited_staff_tokens` (severity *info*) counts live staff-level tokens that aren't limited
  to groups. Every such token existed before the upgrade, so the first findings after it list them all.
- *Migration:* none required. To clear it, mint each replacement "Only what these groups allow"
  (on `/smallstack/tokens/create/`, `create_api_token --group NAME`, or the OAuth consent page),
  then revoke the old token.

**Access review CSV and evidence pack gain columns at the end**
- *Who is affected:* anything that parses the review CSV or the evidence pack's *API credentials*
  sheet by column position, or compares a whole row.
- The review CSV gains `unlimited_tokens` and `token_groups` as its last two columns (blank, not
  zero, for reviews opened before the upgrade). The *API credentials* sheet gains `group_limited`
  and `groups` at the end, and an `active_not_limited_to_groups` total.
- *Migration:* read columns by header name, or add the new ones to a fixed list.

**`make migrate` adds the `decimal3` metric format**
- *Who is affected:* every project (the migration is a choices change on `Metric.format`; no data
  changes).
- `smallstack_dashboards 0018` adds `decimal3` (*Decimal, 3 places — 0.241*) to a metric's format
  choices. Declared ratio measures may now carry a fifth element, `decimals` (0–6), the places
  their values round to; left out, values round to 2 places as before.
- *Migration:* run `make migrate`. To read a rate to the thousandth, add the places to its
  measure (`("batting_avg", "hits", "at_bats", "ratio", 3)`) and give a metric over it the
  `decimal3` format. A test that compares a whole `schema()` column dict for a declared measure
  gains its `decimals` key.

---

## v0.41.0 — scopes, datasets found at lookup time, column labels

The CHANGELOG's *Upgrading from 0.40.1* says the same in brief. No settings or `INSTALLED_APPS`
changes. Without a scope policy (`set_scope_policy`) nothing reads differently.

**`make migrate` adds a `scope` column to the six dashboard kinds**
- *Who is affected:* every project (the migration adds columns; no data changes).
- `smallstack_dashboards 0017` adds `scope` (blank = everyone's, indexed, not editable in forms) to
  metrics, saved cards, dashboards, goal lists, reports and playlists. Every existing row gets the
  blank scope, so it reads exactly as before.
- *Migration:* run `make migrate`. A test that compares a whole row's fields, or a fixture that
  lists them, gains `scope`.

---

## v0.40.1 — MCP sign-in for Claude Desktop and Claude Code

The CHANGELOG's *Upgrading from 0.40.0* says the same in brief. No migrations, no `INSTALLED_APPS`
changes.

**MCP OAuth accepts app-scheme callbacks: new setting `MCP_OAUTH_NATIVE_REDIRECT_SCHEMES`**
- *Who is affected:* projects whose users connect from Claude Desktop or Claude Code (they now
  can), projects with other native MCP clients, and tests that match the authorize endpoint's
  refusal text.
- The authorize endpoint accepts a `redirect_uri` with a scheme listed in the setting (default
  `claude`, for `claude://claude.ai/mcp-auth-callback/...`), besides `https` on any host and `http`
  on a loopback host. The refusal's `error_description` now reads "redirect_uri must be https, http
  on a loopback host, or an app scheme this server allows (MCP_OAUTH_NATIVE_REDIRECT_SCHEMES)".
- *Migration:* none for most projects; the setting comes with `config/settings/smallstack.py`, and
  without it the default is `claude`. To let another native client connect, add its scheme
  (`MCP_OAUTH_NATIVE_REDIRECT_SCHEMES=claude,cursor`); to allow only browser clients, set it empty.
  Don't list `http` or `https`: they're ignored with `mcp_server.W001`. A test that compares the
  refusal text matches the new wording, or `error == "invalid_request"`.

**MCP `initialize` without a valid token is a 401: new setting `MCP_INITIALIZE_REQUIRES_AUTH`**
- *Who is affected:* scripts, tests and uptime checks that POST `initialize` to `/mcp` without a
  bearer token, and clients that can't handle a 401 on the handshake.
- Through v0.40.0 `initialize` answered 200 to anyone, and the first 401 came on `tools/list`.
  Clients decide whether a server needs sign-in from the first answer, so Claude Desktop showed
  "No sign-in" and then failed. Now an `initialize` without a valid token gets 401 with
  `WWW-Authenticate: Bearer realm="mcp", error="invalid_token", resource_metadata="…"`. `ping`,
  `notifications/*`, `resources/list` and `prompts/list` are unchanged.
- *Migration:* send the token on `initialize` (a test: `HTTP_AUTHORIZATION=f"Bearer {raw}"`). Point
  an uptime check at `GET /mcp` (the banner) or `ping`. Only for a client that can't take the 401,
  set `MCP_INITIALIZE_REQUIRES_AUTH = False`.

---

## v0.40.0 — dataset filter keys are checked, markdown lists render as written, MCP refusals and argument types, gunicorn workers

The CHANGELOG's *Upgrading from 0.39.0* says the same in brief, one entry here for each of its
lines (`test_upgrading_covers_the_changelog.py` holds them to it). Two data migrations,
`activity 0007` and `telemetry 0003` (they redact the access API's paths in the request log and in
the captured log records); no `INSTALLED_APPS` changes; one settings line for a project with its own
`SQLITE_OPTIONS` (the last entry).

**A dataset's Python API refuses a filter key it doesn't take.**
- *Who is affected:* code calling `rows()` / `series()` / `scalar()` / `count()` / `queryset()` with
  a dict it didn't build key by key: a whole `request.GET`, a form's `cleaned_data`, a dict carrying
  paging or display options.
- A non-blank key that isn't a filter, or a lookup its column doesn't take (`notes__isnull`), raises
  `ValueError` naming it and listing the filters. Through v0.39.0 it was ignored, so the call returned
  every row. A blank value (`""`, `None`) is still treated as absent.
- *Migration:* keep only the keys the dataset filters on. `ds.filter_column_types()` names them; a
  key is a filter's name or `<name>__<lookup>`:

  ```python
  names = ds.filter_column_types()
  filters = {k: v for k, v in request.GET.items() if k.partition("__")[0] in names}
  rows = ds.rows(request=request, filters=filters)
  ```

  A lookup on a real column that the column doesn't take still raises; catch `ValueError` where the
  keys come from a person. A primary-key lookup (`{"id": 5}`) is refused unless the dataset's
  `filterable=` names `"id"`. REST and MCP callers were already refused, and REST drops a browser's
  key that names no column (`utm_source`).

**Markdown lists render as written.**
- *Who is affected:* content rendered by `render_markdown` (runbook pages, blog posts and their
  preview, CRUD markdown previews, markdown cards) and your own help pages.
- A list straight after a paragraph is a list; a bulleted list followed by a numbered one, with or
  without a blank line, is two lists; a list nested 2 or 3 spaces nests; a numbered list keeps its
  starting number; a code fence indented inside a list item is a code block in that item.
- *Migration:* content that relied on the old rendering, a `- ` line meant to stay inside a paragraph,
  now shows a list: escape the marker (`\- `) or join it to the line above. Blog posts keep the HTML
  stored when they were saved; to re-render them all, run
  `uv run python manage.py blog_rerender --all` (`--dry-run` first says how many).

**MCP: the access read tools refuse with `not_permitted`.**
- *Who is affected:* an MCP client, agent prompt or test that reads the refusal of
  `access_explain_user`, `access_check_permission` or `access_findings` for a caller without
  `accounts.view_user`, and matches its code.
- Those three refused with `forbidden`, a code no other tool sends; they now send `not_permitted`,
  the code every tool uses for "you may not". The message and the `isError` flag are unchanged.
- *Migration:* match `not_permitted` where you matched `forbidden` (`out["error"]["code"]`). The
  vocabulary is `apps.mcp.server.REFUSAL_CODES`, listed in `docs/skills/mcp/write-a-custom-tool.md`.

**MCP refuses a wrong-typed argument before the tool runs.**
- *Who is affected:* MCP clients and agents that send a value of another type than the tool's
  `inputSchema` declares, and tools of your own whose schema leaves out a type they take.
- A value whose type the property doesn't declare (a number for a `string`, `"x"` or `"true"` for an
  `integer` or `boolean`), or `arguments` that isn't an object, is refused `invalid_argument`, naming
  the argument. These used to reach the tool, and either worked by luck or answered JSON-RPC `-32603`.
  A numeric string for an `integer` / `number` and `null` for any argument still pass.
- *Migration:* send the declared type. In a tool of your own, declare every type the handler takes
  (`"type": ["integer", "string"]` for an id that may be a slug). `apps/mcp/tests/test_argument_types.py`
  runs over every registered tool, yours included.

**`WEB_CONCURRENCY` over 4 per CPU core runs 4 per core.**
- *Who is affected:* deploys that set more Gunicorn workers than 4 per core, and images that replace
  the shipped entrypoint (`docker-entrypoint.sh`).
- `gunicorn.conf` cuts the value to 4 per core (and one under 1 to 1), with a warning in the log.
  The cores are the ones the container may use: its CPU quota (`--cpus`, a Kubernetes CPU limit),
  rounded up, or the CPUs it may run on (`--cpuset-cpus`), not the host's. The
  entrypoint now unsets a value that isn't a whole number, or is empty, before it starts gunicorn
  (`scripts/gunicorn-env.sh`), because gunicorn reads the variable with `int()` before
  `gunicorn.conf` and stopped on it.
- *Migration:* to run more workers than that on purpose, set `GUNICORN_CMD_ARGS="--workers N"` (it
  overrides the file). An entrypoint of your own sources `scripts/gunicorn-env.sh` before `exec`ing
  gunicorn, or keeps a whole number in the variable.

**The runbook's Edit content page saves every change as a new version.**
- *Who is affected:* people who used the page's *New version* switch left off to edit a version in
  place, and tests or scripts that post to `/smallstack/runbook/documents/<pk>/edit-content/` and
  expect the version number to stay the same.
- The switch is gone: every save that changes the text cuts a new version, so what it replaces stays
  in the history, and an agent holding the old number (`expected_version`) is refused. The page also
  carries the head's content version (`_content_version`): a save over a write made while it was
  open, an agent's append included, is refused with the typed text kept.
- *Migration:* expect the version to go up by one after a page save. An in-place change stays
  available to code and agents (`service.write_version(mode="overwrite")`, `on_exists="overwrite"`).

**An edit page's row version covers only the many-to-many fields its form edits.**
- *Who is affected:* a CRUDView (or a `RowVersionMixin` `UpdateView`) whose form saves a
  many-to-many field without a form field of that name: a text box of tag names, an `on_form_valid`
  hook that calls `.set()`, a model `save()` that clears one.
- Through v0.39.0 an edit page's version covered every many-to-many field of the row, so an
  account's edit page was refused after a group membership change it neither shows nor saves. A
  page's version (`row_versions.page_version(obj, form)`) now covers every column and only the
  many-to-many fields its form has a field for. REST's `ETag` and MCP's `row_version` are unchanged.
- *Migration:* on such a form, name the field so a change to it made while the page is open still
  refuses the save:

  ```python
  class PostForm(forms.ModelForm):
      row_version_many_to_many = ("tags",)  # saved through tag_names
  ```

  A view that saves a second row (an account and its profile) overrides `row_version(form, lock=False)`
  and joins them with `row_versions.combined(...)` (`apps/usermanager/views.py`).

**REST group writes refuse a key they don't take.**
- *Who is affected:* a script or agent that creates or patches a group over REST with keys the
  endpoint doesn't take: a `permissions` list, a whole group as read back (`members`, `drift`, ...).
- Through v0.39.0 such a key was ignored: `POST {"name": "x", "permissions": [...]}` answered 201
  with a group that granted nothing. It is now a 400, `Unknown key(s) [...]; this write takes [...]`,
  and nothing is created or changed, as the MCP tools refuse an unknown argument.
- *Migration:* send only `name` to create; `name`, `directory_role` and `staff` to patch. Grant a
  permission with `PUT /smallstack/api/access/groups/{group}/permissions/{perm}/`.

**The log's access events need `accounts.view_user`.**
- *Who is affected:* a staff account, script or agent without `accounts.view_user` that reads the
  `apps.access` log lines (who was added to which group, a permission granted) from the log viewer,
  `/api/logger/`, the `logs_*` MCP tools or the `smallstack_log_records` dataset; and code calling
  `apps.telemetry.queries` on a person's behalf.
- Through v0.39.0 every staff account read them there, though the Access pages, REST and MCP ask
  `accounts.view_user`. They are now left out for such an account (a record's detail is 404 /
  `not_found`); a holder of the permission, or a superuser, sees them as before. The `logs` command
  still reads everything.
- *Migration:* give the account that reads them the Access reviewer group (or `accounts.view_user`).
  Code that calls `search_records`, `get_record` or `logger_counts` for a person passes `viewer=user`;
  without it the call reads every record, as an internal caller. To restrict an app's own logger the
  same way: `restrict_logger("apps.myapp", may_read)` in its `ready()`.

**A group name in another alphabet that reads as an existing one is taken.**
- *Who is affected:* a project with group names written wholly in Cyrillic, Greek, Armenian,
  Cherokee or Coptic letters that look like a Latin name (`ТОР` and `TOP`), and one that declares in
  `groups.py` a name an existing group only looks like.
- A word mixing alphabets was refused already. Through v0.39.0 a name written wholly in one of them
  was a different name from its Latin look-alike; now `group_name_key` reads each letter drawn like a
  Latin one as that letter, so creating or renaming to it is refused (400 on REST, the form's error
  on the page, admin and Explorer, `CommandError` from the CLI). Two such groups made before keep
  their names and work as before; renaming either to anything else is fine.
- *Migration:* none for most projects. Run the check below to find look-alike pairs (a declared
  name's look-alike is not adopted; see the next entry but one):

  ```python
  from apps.access.services import colliding_group_names
  print(colliding_group_names())  # e.g. [['TOP', 'ТОР'], ['va', 'να']]
  ```

  It applies the same rule a create or rename does (`group_name_match`: case, spacing, look-alike
  letters in either case), so it lists case pairs made before names were unique ignoring case too.

**A declaration that several existing groups match equally well adopts none of them.**
- *Who is affected:* a project whose database holds two or more groups that a name in `groups.py`
  matches the same way: differing from it only by case or spacing (`ops` and `OPS`, made before
  names were unique ignoring case).
- The sync prefers a group of the exact name, then a case or spacing variant, and adopts the one it
  finds (a look-alike is never adopted; see above). With more than one case or spacing variant it
  now renames none and grants nothing: the declared group doesn't exist until a person settles it. `migrate` prints it, the log
  has a warning, `sync_groups()` lists it under `ambiguous`, and `manage.py check` warns
  `access.W003`.
- *Migration:* if `access.W003` appears, rename all but the group the declaration means (the Access
  page, or `manage.py access group rename <group> <name>`), then run `manage.py migrate`.

**A declaration never adopts a group that only looks like its name.**
- *Who is affected:* a project that declares in `groups.py` a name an existing group matches only
  through look-alike letters: Cyrillic `тор2` beside a declared `TOP2` (read in capitals), Turkish
  `fıles` beside `files`, Cyrillic `ТОР` beside `TOP`.
- Through v0.39.0 the sync made the declared group beside it, a different name then. The two names
  now collide (see the look-alike entry above), and adopting the existing group would rename it and
  give the declared permissions to whoever is in a group someone else named. So only the exact name
  or a case or spacing variant is adopted; a look-alike-only match adopts nothing and makes nothing,
  and the declaration is skipped until a person renames one. `migrate` prints it, the log has a warning,
  `sync_groups()` lists it under `lookalike`, and `manage.py check` warns `access.W004`.
- *Migration:* if `access.W004` appears, decide whether the existing group is the one the
  declaration means. If it is, rename it to the declared name (the Access page, or
  `manage.py access group rename <group> <name>`); its members get the declared permissions on the
  next `manage.py migrate`. If not, rename it (or the declaration) to a name that doesn't collide,
  then run `manage.py migrate`.

**Explorer shows only the rows a ModelAdmin's own `get_queryset(request)` keeps.**
- *Who is affected:* a project with a ModelAdmin that declares `get_queryset` for a model Explorer
  lists (registered with `explorer.register`, `explorer_enabled`, or `EXPLORER_DISCOVER_ALL`).
- Through v0.39.0 Explorer read every row of the model and only the admin changelist applied it.
  Explorer now keeps only the rows that `get_queryset(request)` returns for the same person, on
  every Explorer surface for that model. A `get_queryset` that only annotates or orders changes
  nothing. `LogRecordAdmin` declares one: the access events need `accounts.view_user` there too.
- *Migration:* none, unless the admin's `get_queryset` narrows rows on purpose for the changelist
  alone; then give Explorer a ModelAdmin of its own (`explorer.register(Model, OtherAdmin)`).

**Explorer's context helpers without `user=` hide the rows a ModelAdmin narrows.**
- *Who is affected:* code that calls `explorer.get_group_context()`, `get_app_context()` or
  `get_model_context()` without `user=` for a model whose ModelAdmin declares `get_queryset`
  (Log records, in SmallStack).
- Through v0.39.0 these counted and listed every row; the composability doc's example called them
  that way, so a page built from it showed the access events to any staff account. Without `user`
  they now narrow those rows as for a signed-out viewer. Models are still all listed. An admin
  `get_queryset` that can't take a signed-out viewer (`filter(owner=request.user)`) gives no rows
  for that model and a warning naming it (`apps.explorer.registry`), not an error.
- *Migration:* pass `user=request.user` on a page. Code that wants every row queries the model's
  manager.

**The request log records the access API's paths without the user, group or permission.**
- *Who is affected:* anyone who reads, searches or groups the request log (the Activity pages, the
  `smallstack_requests` dataset, the API doctor, Explorer) for access API calls by user or group.
- The middleware now stores `/smallstack/api/access/users/***/groups/***/` for a membership change
  (and `***` for the user, group and permission on every `/api/access/` route), since every staff
  account reads the request log. `migrate` runs `activity 0007`, which rewrites the rows already
  stored, and `telemetry 0003`, which does the same for the log records captured before (a `Not
  Found:` or `Method Not Allowed:` line naming the path, in the log viewer); neither can be undone.
- *Migration:* none. Find who changed what in the access events (`/smallstack/access/events/`, or
  `GET /smallstack/api/access/events/`), which a holder of `accounts.view_user` reads; the request
  id joins a row to its events and log lines.

**REST access writes that take no body refuse one.**
- *Who is affected:* a script or agent that sends a body (JSON, form-encoded or multipart) with the
  membership or permission
  `PUT` / `DELETE` under `/smallstack/api/access/` (`users/{user}/groups/{group}/`,
  `groups/{group}/permissions/{perm}/`, `users/{user}/permissions/{perm}/`).
- Through v0.39.0 the body was ignored, so a key the endpoint doesn't have (an expiry, a reason)
  answered 200 as if applied. A non-empty body, JSON or form, is now a 400 naming its keys, and
  nothing changes.
- *Migration:* send no body, `{}`, or a form with no fields (an empty `FormData` is fine). The other REST writes are unchanged: CRUD writes still answer
  2xx naming what they didn't take under `ignored`, and the group create and patch refuse an unknown
  key.

**The dashboards stylesheet is three sheets, and edit mode's data is fetched.**
- *Who is affected:* a project template that links `dashboards/css/dashboards.css` to draw
  the dashboards app's own pages or classes (a copy of the index, a metric or report page, a
  goals or playlist view, the builder); a project that overrides `dashboards/dashboard.html`;
  and code or tests that read `#dash-editor-data` from a dashboard page or
  `response.context["editor"]`.
- `dashboards.css` now holds only what a viewed dashboard draws (it was 195 KB,
  render-blocking on `/smallstack/`, and 97% of it unused there: page-experience PX-4). The
  other pages' rules moved to `dashboards-pages.css`, and the component builder's, edit mode's
  and the Add card dialog's to `dashboards-editor.css`. Every SmallStack template links what it
  uses, and `{% dashboards_assets %}` brings both of the first two.
- The dashboard page no longer writes edit mode's data into the page (18 KB of JSON on every
  view). `dashboard.js` fetches it from `dashboards/d/<slug>/editor/` (`dashboards_editor`;
  editors only, a 403 for anyone else) when arranging first opens, and `#dash-page` carries
  `data-editor-url` and `data-layout-version` instead. Its cards' requests start after the first
  paint (`hx-trigger="dash-start, …"`, which `dashboard.js` fires), not at load. And it leaves
  out Django admin's `forms.css` (base.html's new `{% block admin_forms_css %}`): a viewed
  dashboard draws no form, and the card editor loads it back in its place (`EDITOR_MEDIA["base_css"]`).
- *Migration:* add the pages sheet after the first link wherever your templates link
  `dashboards.css` for anything but a dashboard's cards, and the editor sheet, between the two,
  where they draw the builder or the app's forms:

  ```django
  <link rel="stylesheet" href="{% static 'dashboards/css/dashboards.css' %}">
  {# the builder, or the app's form pieces (.mb-field, .df-choice): #}
  <link rel="stylesheet" href="{% static 'dashboards/css/dashboards-editor.css' %}">
  <link rel="stylesheet" href="{% static 'dashboards/css/dashboards-pages.css' %}">
  ```

  An overridden `dashboard.html` takes the new `#dash-page` attributes and the cells'
  `hx-trigger` from the shipped one (or it keeps the old behaviour and the old cost: a page
  without `data-editor-url` has no edit mode). Read the editor's data in a test with
  `client.get(reverse("dashboards_editor", kwargs={"slug": slug})).json()`.

**A project with its own copy of `SQLITE_OPTIONS` adds the connection class.**
- *Who is affected:* a project whose `DATABASES["default"]["OPTIONS"]` is its own dict (copied from
  an older `base.py`, or written in `production.py`) rather than `base.SQLITE_OPTIONS`. A project that
  uses `SQLITE_OPTIONS` as shipped gets the fix with the merge and does nothing.
- On a brand-new database file, the first connection's `PRAGMA journal_mode=WAL` and the log
  writer thread's connection can refuse each other, so `make setup` (the first `migrate`) failed
  now and then with "database is locked" (OPS48). `SQLITE_OPTIONS` now sets
  `"factory": SQLiteConnection`, which retries only that one-time switch, within the same 5-second
  budget as `timeout`. Without it the race stays.
- *Migration:* merge `config/settings/_sqlite.py`, then add the import and the key to your options:

  ```python
  from config.settings._sqlite import SQLiteConnection  # in config/settings/*.py: from ._sqlite import ...

  DATABASES = {
      "default": {
          "ENGINE": "django.db.backends.sqlite3",
          "NAME": DATABASE_PATH,
          "OPTIONS": {
              # ...your transaction_mode, timeout and init_command as before...
              "factory": SQLiteConnection,
          },
      }
  }
  ```

  Postgres and other databases: nothing to do (the key is SQLite's).

---

## v0.39.0 — stale approvals, row versions, API rate limits, migration_doctor, gunicorn workers

The CHANGELOG's *Upgrading from 0.38.2* says the same in brief.

**Migrations.**
- *Migration:* `make migrate` runs `smallstack_approvals 0004` (`ApprovalRequest.target_fingerprint`,
  the `stale` status) and `smallstack 0010` (the API rate limits). Neither rewrites a table.

**API rate limits are on by default.**
- *Who is affected:* any script, integration or agent calling REST or MCP with an API token.
  Browser sessions are not limited.
- Each token may make 120 reads and 30 writes a minute (a staff account's tokens ×2). Over it, REST
  answers `429` with `Retry-After`; MCP refuses with the new `rate_limited` code.
- *Migration:* for a token that needs more, set its own limit on its page or with
  `sc token limit <prefix> <n|none>`; raise the site's at `/smallstack/api/limits/`; or set
  `SMALLSTACK_API_RATE_LIMITS` (`"enabled": False` turns them off). If you keep test settings of your
  own, add `SMALLSTACK_API_RATE_LIMITS = {**SMALLSTACK_API_RATE_LIMITS, "enabled": False}`.

**Gunicorn workers.**
- *Who is affected:* deploys using the shipped `gunicorn.conf`, which ran a fixed 2 workers.
- It now runs `WEB_CONCURRENCY` workers, 1 by default.
- *Migration:* to keep two, set `WEB_CONCURRENCY: "2"` under `env.clear` in `config/deploy.yml`.
  `docs/skills/kamal-deployment.md` → *Workers* says when more than one is worth the memory.

**Approvals can end `stale`.**
- *Who is affected:* code that lists every approval status, and kinds whose target changes on its own.
- Approving after the target changed (or was deleted) makes the request `stale` and applies nothing;
  the kind's callback runs with that status.
- *Migration:* add `stale` where you enumerate statuses. For a target with fields that move by
  themselves, give the kind `fingerprint=` (the data its decision depends on) or `fingerprint=False`.

**Row versions.**
- *Who is affected:* tests comparing a whole MCP `get_`/`create_`/`update_` result, edit-form templates
  of your own, and models whose columns change as they're used.
- Those results gain a `row_version` key; REST detail answers gain an `ETag`; `sc get` prints a line.
- *Migration:* update exact-dict assertions. In your own `<model>_form.html`, add
  `{% if row_version %}<input type="hidden" name="{{ row_version_input }}" value="{{ row_version }}">{% endif %}`
  after `{% csrf_token %}` to protect it. List bookkeeping columns (a counter, `last_used_at`) in the
  model's `row_version_ignore`, or saving its edit form while it's in use reports a conflict.

---

## v0.38.2 — one shape for MCP refusals, typed tool output

The CHANGELOG's *Upgrading from 0.38.1* says the same in brief. No migrations, settings or
`INSTALLED_APPS` changes for a running site.

**MCP refusals.**
- *Who is affected:* an MCP client, agent prompt or test of yours that reads a shipped tool's
  refusal: `out["error"]` as text, or a `problems` list (dashboards).
- Every shipped tool now refuses with `{"error": {"code": ..., "message": ..., "fields": ...}}`
  (`fields` only for validation failures). The message texts are unchanged.
- *Migration:* read `out["error"]["message"]`, and `out["error"]["fields"]` where you read
  `problems`. Branch on `out["error"]["code"]` (`invalid_argument`, `not_found`, `not_permitted`,
  `validation_error`, `conflict`, `unsupported`). A test like `assert "no metric" in out["error"]`
  now fails, because `in` on a dict checks its keys.
- Your own tools that return `{"error": "<text>"}` keep working and are still flagged `isError`;
  `tool_error()` from `apps.mcp.server` is the new form (`docs/skills/mcp/write-a-custom-tool.md`).

**Output schemas in the test suite.**
- *Who is affected:* projects that take upstream's `config/settings/test.py`.
- `MCP_VALIDATE_OUTPUT_SCHEMAS = True` checks every result of a tool with an `outputSchema`
  against it and fails the test on a mismatch. It needs `jsonschema`, which the dev group already
  pulls in. Tools of yours without a schema (no `output_schema=`, no `-> Result | ToolError`
  annotation) aren't checked.

---

## v0.38.0 — help on dashboards and cards, widget rows for Download data

The CHANGELOG's *Upgrading from 0.37.0* says the same in brief. No settings or `INSTALLED_APPS`
changes.

**A migration.**
- *Migration:* `make migrate` runs `smallstack_dashboards 0016`, which adds `Dashboard.about` (the
  dashboard's *Help*, blank by default). Nothing else changes until someone fills it in.

**`DashboardWidget.get_rows`.**
- *Who is affected:* a widget of your own (`DashboardWidget` subclass) that already defines a method
  named `get_rows` for its own purposes.
- A widget that overrides `get_rows` now offers *Download data* on its dashboard card and its rows
  in `dashboard_snapshot`; SmallStack calls it like `get_data` and expects a list of dicts, one per
  row, its keys the column headings. Anything else is reported as the widget failing.
- *Migration:* rename your method, or have it return rows in that shape.

**A card's `about`.**
- *Who is affected:* a dashboard layout (or saved card placement) that stored an `about` key for
  something else.
- `about` is now the card's help text, shown behind an ⓘ: text up to 1000 characters, checked on
  save. A layout with another value there is refused until it's text or removed.

**CRUD table tooltips.**
- *Who is affected:* tests or tooling that read a CRUD table cell's `title`.
- When a column's `field_transforms` entry returns plain text, the cell's `title` is that text
  instead of the stored value (a report's periods read "Last month", not `["pmtd"]`). A transform
  that returns HTML keeps the stored value as before.

---

## v0.37.0 — card downloads and links, a quieter dashboard header, the wallboard

The CHANGELOG's *Upgrading from 0.36.2* says the same in brief. No settings, migrations or
`INSTALLED_APPS` changes.

**The dashboard header's controls.**
- *Who is affected:* a page of your own that includes `dashboards/includes/dashboard_controls.html`,
  or tests that read a dashboard page's header.
- The controls are one row: how fresh the cards are (Refresh is the ↻ icon, `#dash-refresh`; Full
  screen the ⛶, `#dash-wall`), then **Edit layout** (`#dash-edit`) and a ⋯ menu (`<details
  data-dash-more>`) with Settings, Saved cards (was *Cards*), Share… (`#dash-share`), Duplicate…,
  Wall screen, Reset to default… and Archive…/Restore. A viewer gets a Duplicate button instead.
- *Migration:* nothing for a page that includes the template. A test that looked for `>Duplicate<`
  or `>Cards<` on an editor's dashboard page looks for `>Duplicate…<` / `>Saved cards<`.
  `dashboards/partials/default_badge.html` takes two new optional flags (`badge_only`,
  `reset_only`); without them it draws as before.

**`options.more` on every card.**
- *Who is affected:* a card type of your own (`register_component_type`) with an option named `more`.
- Every card now takes `options.more = {url, label?, new_tab?}`, a link to a page at its foot,
  checked on save (a page of this site or an http(s) address) and drawn by `render_cell`.
- *Migration:* rename your option, or a card that sets it is refused on save.

**Table header labels.**
- *Who is affected:* a project that overrides `smallstack/crud/includes/table.html` or
  `smallstack/crud/includes/sortable_th.html`.
- The label is now `<span class="th-label">`, so it can shrink with its column. Resizable headers
  (`th[data-field]`) clip what they hold, and `.col-resizer` sits inside the header's right edge.
- *Migration:* add the class to your override's label span; without it the header still clips, it
  just can't shorten the label.

---

## v0.36.2 — dimension columns, a sitemap without the home page

**`SMALLSTACK_SITEMAP_HOME`.**
- *Who is affected:* a project whose `/` redirects (to a dashboard, to sign-in) or needs sign-in.
- The sitemap listed `/` unconditionally, so it advertised a URL that isn't a page and
  `test_every_sitemap_url_answers_an_anonymous_visitor` failed. Set `SMALLSTACK_SITEMAP_HOME = False`.

**`@dataset(dimensions=[...])`.**
- *Who is affected:* a dataset that declared a number column (a pod, store or floor number, a fiscal
  year) as `"string"` so builders would group by it, and now gets `datasets.W003`.
- Declare the column as its real type and list it in `dimensions=`. It stays groupable, number
  filters (`pod__gte`) apply again, and the warning goes. Saved filters on that column that compared
  it as text (`pod__icontains`) need rewriting as number comparisons.

**Test skips you can drop.** The framework tests that assumed the stock home page, branding, logos,
nav groups or `apps/showcase` now hold on a project that changes them; the CHANGELOG lists them.

---

## v0.36.0 — stricter group rules, gzip, linked-card publishes, session CSRF always on

The CHANGELOG's *Upgrading from 0.35.1* says the same in brief.

**`SMALLSTACK_API_SESSION_CSRF` is removed.**
- *Who is affected:* a project that set it to `False` (in settings or the environment) so that
  its own scripts could write to the REST API on a browser session without `X-CSRFToken`.
- The setting is no longer read: such a write is refused (403), whatever it says. Token
  (Bearer/Basic) callers are unaffected. `manage.py check` warns `smallstack.W002` while the
  setting is still present.
- *Migration:* find the callers in the log ("allowed because SMALLSTACK_API_SESSION_CSRF=False"),
  make them send `X-CSRFToken` (the `csrftoken` cookie) or use an API token, then remove the
  setting.

**Group names and role keys are compared ignoring case.**
- *Who is affected:* a project that declares groups with `register_group`.
- `register_group` raises `ValueError` **at import** for a declaration whose name or
  `directory_role` differs from another declaration's only by case, so the project won't start.
  Rename one of them. On the next `migrate`, a declaration whose group already exists under another
  case or spacing adopts that group and renames it to the declared spelling (logged). Existing
  groups whose names now collide stay as they are, but can't be renamed into each other.

**Changing a group's permissions or directory link needs more.**
- *Who is affected:* staff who edit groups with `auth.change_group` but don't hold
  `accounts.change_user`.
- Marking a group directory-managed, changing its role or *Members are staff*, or making it local
  now needs `accounts.change_user` (and every permission the group grants). Django admin's group
  form, like the Access pages, offers and accepts only the permissions the editor holds, and
  taking a permission off a group needs holding it.
- *Migration:* give the people who do this `accounts.change_user` (and the permissions their
  groups grant), or have a superuser do it.

**Access writes and membership requests need `accounts.view_user`.**
- *Who is affected:* a project with a role (a group, or direct permissions) holding
  `accounts.change_user` but not `accounts.view_user`, or scripts whose token owner holds only
  `auth.*_group`.
- Changing membership (the Access pages, REST, `manage.py access grant`/`revoke`), deciding a
  membership approval, and seeing one at all now need `accounts.view_user`, the read bar the
  Access pages always asked. So do group writes (REST, the CLI, Django admin and Explorer). Such a
  role loses sight of pending membership requests. Give it `accounts.view_user` (the shipped
  *User manager* group has it) or add its people to *Access reviewer*.
- *Migration:* `access 0010` gives old pending membership requests their group's id (one
  whose group name has moved since is refused on approval instead); `access 0011` redacts the
  in-app notices about membership requests that such a role already received. Both are one-way:
  reversing `access 0011` is a no-op, and the redacted notices stay redacted.
- **Webhooks:** an event about an approval request whose kind has a `view_permission`
  (`access.membership`, `access.review_remove`) now carries only `{id, kind, status,
  timestamps, "restricted": true}`. An integration that read the title, reason or account from
  such an event fetches the request from `resource.url` with a token that may see it.
  `smallstack_approvals 0003` cuts deliveries already stored the same way (one-way). Review the
  endpoints subscribed to `smallstack_approvals.*` or `*`: any staff account can create one, and
  until this release they received membership requests in full.
- **Webhooks:** `access.review.signed` now carries only `{id, scope, period_start, period_end,
  status, signed_at, "restricted": true}` in `data`. A GRC integration that read the signer, the
  note or the counts from the event fetches `resource.url` (`/smallstack/api/access/reviews/<id>/`)
  with a token whose owner holds `accounts.view_user`. `access 0012` cuts deliveries stored
  before (one-way).

**Pending membership requests get their group's id.**
- *Who is affected:* a project with `access.membership` approval requests still pending from v0.35.1
  or earlier (they named their group only by name).
- Migration `access 0010` fills in the group's id for each pending request whose group still has
  that name. A request whose group was renamed away, or whose name another group took since, is
  refused when someone decides it, with the reason, instead of adding the person to whichever group
  now carries the name. Nothing to do beyond `migrate`; re-file any refused request.

**Compression and a Permissions-Policy header.**
- *Who is affected:* a project whose settings define their own `MIDDLEWARE` list instead of
  extending the base one.
- *Migration:* add `"apps.smallstack.middleware.CompressionMiddleware"` (Django's
  `GZipMiddleware`, minus file downloads and already-compressed formats) right after
  `"whitenoise.middleware.WhiteNoiseMiddleware"`. Leave it out if a proxy in front of the app
  already compresses responses. Check with
  `curl -sI -H 'Accept-Encoding: gzip' https://<host>/ | grep -i content-encoding`.
- Add `"apps.smallstack.middleware.PermissionsPolicyMiddleware"` after `SecurityMiddleware` to
  send the default Permissions-Policy (`SMALLSTACK_PERMISSIONS_POLICY`). A page of yours that uses
  the camera, microphone, geolocation, payment, USB or motion sensors needs that feature allowed in
  the setting.
- The shipped `gunicorn.conf` no longer sends `Server: gunicorn`; set `GUNICORN_SERVER_HEADER=1`
  to keep it. A project with its own gunicorn config is unaffected.

**`/sitemap.xml` and `/robots.txt`.**
- *Who is affected:* a project with its own `static/robots.txt`, its own `INSTALLED_APPS`, or its
  own `/robots.txt` route.
- `/robots.txt` was a redirect to `/static/robots.txt`. It is now served by
  `apps.smallstack.sitemaps.robots_txt`: your `static/robots.txt` as it is (allow-all when there is
  none), plus `Sitemap: <this site>/sitemap.xml` unless the file already has a `Sitemap:` directive
  line.
- `SMALLSTACK_SITEMAP_ENABLED = False` makes `/sitemap.xml` a 404 and leaves the `Sitemap:` line
  out. It does **not** stop the base serving `/robots.txt`. To serve your own, put your route for
  `robots.txt` ahead of the base's in `config/urls.py`.
- `/sitemap.xml` needs `"django.contrib.sitemaps"` in `INSTALLED_APPS` (the base settings list it).
  Without it the sitemap is a 404, the `Sitemap:` line is left out, and `manage.py check` warns
  `smallstack.W004`.

**Below 1280 px the topbar nav gives way to the sidebar; a *Site default* palette.**
- *Who is affected:* a project that overrides `smallstack/includes/sidebar.html`, or has a base
  template of its own that loads `config.js`.
- Below 1280 px, on pages with a sidebar, the topbar nav is hidden (`theme.css`) and the sidebar
  carries its links. The shipped sidebar renders the `topbar` section's items as `<li class="nav-item nav-topbar-item">` (shown only below 1280 px), and a parent's own page as the first entry of
  its submenu when `item.own_page` is set. A sidebar of your own should do the same, or those links
  can't be reached below 1280 px. With the sidebar disabled the topbar nav stays.
- `config.js` takes `data-site-palette="{{ system_color_palette }}"`; the *Site default* swatch uses
  it to show the site's palette at once. Without it, the swatch still stores "follow the site", and
  the next page shows the site's palette.

**Palettes remembered in the browser.**
- *Who is affected:* anonymous visitors who picked a palette from the user menu on an earlier
  version.
- Palettes that earlier versions wrote to the browser on every page load are dropped once, so the
  site's configured palette applies again; such a visitor sees the site's palette until they pick
  one again. Signed-in people keep the palette in their profile.

**Linked cards: a single stat, gauge or table can't *send clicks*.**
- *Who is affected:* dashboards and saved cards with `options.publish` on a `metric`, `gauge` or
  `table` card; app defaults (`Defaults`) that ship one; card types of your own.
- A write that adds or changes such a `publish` is refused. One already stored is inert: no click
  sends on it, the page writes no `data-publish`, and the arrange list, `warnings` and the
  builder's suggestions don't count it as a sender. It stays as stored while the card is left
  alone, and the card's next design change drops it (the Edit card dialog, `dashboard_update_card`,
  a layout write or a saved card's edit) instead of refusing the edit.
- An **app default** is a new write: a default dashboard or saved card that ships such a publish
  now syncs as `error` (nothing is created; `sync_defaults` reports it). Remove the `publish` from
  the declaration. A card listening on that channel then has no sender, which is what it already
  had in practice.
- A **card type of your own** whose only click opens all its rows can set
  `ComponentType(sends_slices=False)` to stop offering *Send clicks to*.
- `listen.map` now also refuses a target column the card's data can't filter (it failed on every
  click before), and channel names with a trailing newline are refused.

**Tests that assert a URL is absent from a page.**
- *Who is affected:* a project whose own tests check a path isn't on a page (`"/things/" not in body`).
- The cookie banner is now rendered on the server, and its form carries a hidden `next` input holding
  the page's own URL, so such an assertion can fail on the page's own address. Match the link
  instead: `'href="/things/"' not in body`.

**Optional, for a base template of your own.**
- If it links `theme.css`, add
  `<link rel="preload" as="style" href="{% static 'smallstack/css/core.css' %}">` before it.
- Load `theme.js` (and `config.js`, if you load it) with `defer`.
- A card type's script can now arrive after `DOMContentLoaded` (`{% component_media %}` loads only
  the types a page shows), so it should register at the top level of its file
  (`card-types.md`, *Scripts*).

---

## v0.35.0 — stored date filters count whole days

**Who is affected:** a project with saved metrics, saved cards or dashboard cards whose filter
compares a date column, or asks whether a text column is empty; goals built on those metrics.

**What changed.** A date without a time now means that whole day on every comparison, `between`
includes its high end on every date column, and "is empty" on a text column also counts `""`:

| Stored filter | 0.34.1 | Now |
|---|---|---|
| `between 2026-01-01 and 2026-01-31` (date or datetime column) | stopped before the 31st | includes the 31st |
| `between …T00:00 and 2026-01-31T00:00` (a time at the high end) | stopped before that instant | includes it |
| `= 2026-01-31` on a datetime column | only midnight | the whole day |
| `!= 2026-01-31` on a datetime column | excluded only midnight | excludes the whole day |
| `> 2026-01-31` on a datetime column | after midnight | from Feb 1 |
| `<= 2026-01-31` on a datetime column | up to midnight | through the end of the 31st |
| `<col>__lte=2026-01-31` / `__gt=` (flat) | as `<=` / `>` above | as `<=` / `>` above |
| `is empty` / `is not empty` on a text column | NULL only | NULL or `""` |

`>=` and `<` with a date, and any comparison with a time other than `between`'s high end, are
unchanged. "Today", relative days (`today-30d`), day boundaries, a trend chart's days and weeks,
and the period a goal-list capture files under are now worked out in the site's `TIME_ZONE` for
every reader; a browser session used the viewer's profile zone.

**Values the new rules refuse.** A stored value is now proven against its column when the filter is
saved and when it is read. These saved on 0.34.1 and are refused now:

| Stored filter | 0.34.1 | Now |
|---|---|---|
| `between` with its ends reversed on a number or date (`between 2026-01-31 and 2026-01-01`) | counted 0 | refused: "swap them" |
| a time of day that isn't `H:MM` / `HH:MM` / `HH:MM:SS` (`= 18`, `9am`) | counted 0 | refused |
| a value its column can't hold: a malformed UUID, a duration that doesn't parse, `1.5` on an integer, a related-row key that isn't one | a 500, or compared loosely | refused |
| a flat bare date that didn't parse (`?due_on=soon`) | every row | a 400 |

What you see: on the page the card shows only *This metric's filter no longer applies to its
dataset*, never a number. The reason is in `problems`: per card in `dashboard_snapshot` (MCP) and
`GET …/boards/<slug>/values/` (REST), in `metric_value` / `metric_preview`, and on each
`can't be applied: <reason>` line of `dashboards_filter_changes` (`can't be evaluated: <reason>` when
counting it fails). A **metric** with such a filter can't be saved at all, a rename included,
until its filter is fixed. A **card** (a dashboard's own card or a saved card) can still be moved,
resized, renamed or retitled; changing its filter is refused until the new filter is valid.

**Migration.**

1. After merging (no migrations), run:
   ```bash
   uv run python manage.py dashboards_filter_changes
   ```
   It prints each saved metric, saved card and dashboard card whose filter counts differently,
   with the rows before and after, and changes nothing (`--all` lists the unchanged too):
   ```
   metric jan_orders (orders): Placed between 2026-01-01 and 2026-01-31: 41 → 44 rows
   metric far_future (orders): Placed ≤ 9999-12-31 23:59: an error (OverflowError: …) → 20 rows
   ```
   A line that starts `an error (…)` is a filter 0.34.1 couldn't count (its card showed an error)
   that counts now: a change, like the others.
2. For each changed count, decide which is meant. The new count is usually what the filter said; to keep the
   old one, write the time: `between 2026-01-01 and 2026-01-30` (or `< 2026-01-31`),
   `= 2026-01-31T00:00`, `> 2026-01-31T00:00`, `<= 2026-01-31T00:00`.
3. Fix each `can't be applied` line: swap a reversed `between`, write a time as `18:00`, correct the
   value. Fix saved cards and metrics first (each on its own page, or `update_component` /
   `update_metric`), then the cards a dashboard holds itself (`dashboard_update_card` or the card's
   Edit), one at a time: a dashboard with several such cards stays editable, its other cards, its
   name and its layout included, and `dashboard_snapshot` lists each card's `problems`. Run the
   command again until it lists no `can't be applied` or `can't be evaluated` line. The changed-count
   lines stay: the command compares with what 0.34.1 counted, so they're listed for as long as the
   filter keeps its new meaning, and they are the ones you decided to keep in step 2.
4. Goal lists judge these metrics, so a goal may move between on target and missed. Captures
   already taken keep their values.
5. `manage.py check` may list `datasets.W002` / `W003` for a `@dataset` column's declared type
   (see the CHANGELOG).
6. **`SMALLSTACK_API_SESSION_CSRF`** (the 0.33.0 escape hatch) is still honoured in this release
   and goes in 0.36.0; it was due in 0.35.0. If you set it to `False`, fix the callers the log
   names now.

---

## v0.34.0 — directory sign-in, View as, one gate per model, superuser-only backups

**Who is affected:** every project (four migrations); projects with directory sign-in; projects whose
staff use Backups or Explorer; projects with access checks in `view_mixins` or mixins that override
`dispatch` / `get_test_func`.

**Migration.**

1. `make migrate`. `accounts.0004` adds a case-insensitive unique constraint on `User.email`. If two
   accounts share an address that differs only in case, the migration stops **before changing
   any account** (other apps' additive migrations earlier in the same run may already have applied) and lists them (`#<id> <username> <email>`). Decide which keeps the address, clear or
   change the others (`User.objects.filter(pk=<id>).update(email=None)` or the User Manager), and run
   `migrate` again. The other three add access event kinds and a nullable `RequestLog.viewed_as`.
2. **Middleware.** Add View as, and the trusted proxy if you sign in behind one, in this order:
   ```python
   MIDDLEWARE = [
       ...,
       "django.contrib.auth.middleware.AuthenticationMiddleware",
       "apps.access.providers.proxy.TrustedProxyMiddleware",  # only behind a sign-in proxy
       "apps.access.view_as.ViewAsMiddleware",
       ...,
       "apps.activity.middleware.ActivityMiddleware",
       "apps.access.view_as.ViewAsReadOnlyMiddleware",
       ...,
   ]
   ```
   Run `manage.py check` and fix any `access.W101` / `W102` / `W103` (View as order, or missing:
   until both are installed, View as is refused) or `W010` / `W011` (proxy). To turn View as off:
   `SMALLSTACK_VIEW_AS_ENABLED=False`. With your own root URLconf, also add
   `handler403 = "apps.smallstack.error_views.permission_denied"` so the 403 page shows the refusal
   (a project's own `403.html` gets `refusal`, blank unless SmallStack refused on purpose).
3. **Email linking is off.** If directory sign-in relied on finding pre-SSO accounts by email, link
   them on purpose (recommended):
   ```python
   from apps.access.directory import link_identity
   link_identity(user, "entra", oid)   # once per person; idempotent
   ```
   or set `SMALLSTACK_DIRECTORY_LINK_BY_EMAIL=True`, knowing it now matches only accounts that are
   active, not staff or superuser, have **no usable password** and no directory identity.
4. **Behind a sign-in proxy** (Azure Easy Auth, oauth2-proxy, Pomerium, Authelia, Cloudflare
   Access): replace your own header middleware with `TrustedProxyMiddleware` and a reader:
   ```python
   SMALLSTACK_DIRECTORY_PRINCIPAL_READER = "apps.access.providers.easyauth.read_principal"   # Azure
   # or "apps.access.providers.headers.read_principal" with SMALLSTACK_DIRECTORY_HEADER_* settings
   ```
   and `SMALLSTACK_DIRECTORY_PROXY_TRUSTED=True` **only** in the deployment the proxy fronts. A
   malformed principal is a 403; Easy Auth principals from non-Entra providers are refused.
5. **Role collisions.** `access.E001` names a directory role value two groups claim; until it's
   fixed, a sign-in sending it is refused.
6. **Backups:** staff who aren't superusers lose the Backups pages, downloads, and the backups
   dataset and calendar. Give the job to a superuser, or run `manage.py backup_db` on the server.
   Restoring a backup signs everyone out. With a `DatabaseCache`, run `createcachetable` first:
   a scrub target missing from the file now fails the backup.
7. **Explorer and related tabs** follow a model's CRUDView gate. A related tab also applies the
   child view's login/staff mixins and its `get_detail_queryset` row scoping: a tab over a staff-only
   child disappears for members (its URL 404s); if those rows belong to the parent row, add the
   accessor to the parent's `related_tabs_follow_parent`. Staff who don't pass a model's
   `required_permission` / `model_permissions` / `PermissionRequiredMixin` lose it in Explorer and
   in related tabs. To keep Explorer wider on purpose: `explorer_wider_than_view = True` on its
   ModelAdmin.
8. **`view_mixins` access checks** (e.g. `{Action.DELETE: [ManagersOnlyMixin]}`) and mixins
   overriding `dispatch` / `get_test_func` now raise `smallstack.W003` and are refused off the page.
   For a per-action rule, override `has_model_permission(request, action)` on the CRUDView; for a
   mixin that never refuses anyone, add `narrows_access = False`.
9. Code matching refusal text: REST/MCP say "You don't have the permission XCRUDView requires
   (perm, …)"; `sc` says "<user> lacks the permission XCRUDView requires (…)".
10. **Downstream tests:** `apps.smallstack.isolation.DIRECTORY_DEFAULTS` pins
    `SMALLSTACK_DIRECTORY_LINK_BY_EMAIL=False`; a test relying on email linking sets it to `True`
    and uses an account without a usable password, or calls `link_identity`.
11. Template libraries renamed: `access_tags` → `smallstack_access`, `access_approval_tags` →
    `smallstack_access_approvals` (change the `{% load %}` line in any copied template). A project
    tag library with the same name as one of SmallStack's now fails `manage.py check`
    (`smallstack.E001`); rename yours.
12. **A CRUDView whose mixin narrows access past staff** is refused on REST, MCP, search and
    `sc --user` until it declares `required_permission = "<app>.<codename>"` (or overrides
    `has_model_permission`). `manage.py check` lists each one as `smallstack.W003`.
13. **Datasets over a gated model:** `manage.py check` may list `datasets.W001`. Add
    `required_permission=` to the `@dataset` (usually the CRUDView's value), or
    `wider_than_view=True` if it's meant to be readable more widely. Nothing is refused until you do.
14. **Templates you override:** a project with its own `403.html`, `404.html` or
    `smallstack/base.html` adds, inside `<body>`:
    ```django
    {% if request.view_as %}{% include "access/includes/view_as_bar.html" %}{% endif %}
    ```
15. **`pyproject.toml`** gains a `[dependency-groups]` table with the same list as the `dev`
    extra, so a plain `uv sync` keeps ruff and mypy. Take it when you merge, add any dev tool of
    your own to both lists, then `uv lock`.
16. **`SMALLSTACK_API_SESSION_CSRF`** (the 0.33.0 escape hatch) is still honoured in this release
    and goes in 0.35.0. If you set it to `False`, fix the callers the log names now.

---

## v0.33.0 — access reviews, the evidence pack, directory-managed groups

**Who is affected:** projects that set `SMALLSTACK_PRIVATE_MEDIA_PREFIXES` themselves, projects that
grant `is_superuser` or set `user.groups` from a sign-in backend, and every project (three migrations).

**What changed.** The Access app gains reviews, stored evidence packs and directory identities, and
SmallStack ships a sixth group, *Access attester*.

**Migration.**

1. `make migrate`. This adds the review, review item, evidence bundle and directory identity tables,
   `signed_request_id` on reviews and a `directory_role` on declared groups, and creates the *Access attester* group with no members.
2. If you set `SMALLSTACK_PRIVATE_MEDIA_PREFIXES` in `.env` or settings, add `access/` to it.
   Otherwise stored evidence packs are served by the public `/media/` route.
3. Nothing is scheduled unless you set `SMALLSTACK_ACCESS_REVIEW_CADENCE=quarterly`. If you do, run a
   worker for the scheduler, and `db_worker --queue-name webhooks` for the `access.review.signed`
   deliveries, and set `SITE_URL` so the emailed and webhook links are absolute.
4. **Session writes to the API need the CSRF token.** A browser script that POSTs/PUTs/PATCHes/
   DELETEs to `/smallstack/api/…` (or your own `@api_view` / `authenticate_api_request` views) on the
   signed-in session must now send `X-CSRFToken` (the `csrftoken` cookie's value), or it gets 403.
   Scripts and SPAs that use an API token are unaffected. A hand-written JSON view whose POST is a
   pure dry run may pass `authenticate_api_request(request, check_csrf=False)`.
   **Deprecation path:** if you can't add the header before upgrading, set
   `SMALLSTACK_API_SESSION_CSRF=False` for this release. Session writes without the token are then
   allowed and each is logged (`apps.smallstack.api`, WARNING: method, path, reason; a route with its
   own CSRF check, such as the dashboard picture upload, still refuses), and
   `manage.py check` warns `smallstack.W002`. Grep the log for "allowed because
   SMALLSTACK_API_SESSION_CSRF=False", fix those callers, then remove the setting. The switch is
   removed in 0.35.0 (it was due in 0.34.0 and was kept one more release).
5. Tests that build a session write with `RequestFactory` and call an API view directly set
   `request._dont_enforce_csrf_checks = True`, as Django's test `Client` does.
6. Staff without `accounts.view_user` no longer see the *Users* card on `/smallstack/` (it shows
   account counts); give a widget of your own that shows account or access data a `visible_to`.
7. If a sign-in backend sets `user.groups` or `is_superuser` from claims, move it to
   `apps.access.directory.sign_in` and declare the groups with `directory_role`
   (`docs/skills/directory-sso.md`, "The migration from 'we already set groups ourselves'").

---

## v0.32.0 — the Access app

**Who is affected:** every downstream project (a new app and a middleware line), and any project
with its own copy of `config/settings/base.py` or `apps/smallstack/site_urls.py`.

**What changed.** `apps/access` records every change to access and provides `/smallstack/access/`.
It needs an app entry, a middleware entry and a migration.

**Migration.**

1. `config/settings/base.py`: add `"apps.access",` to `INSTALLED_APPS` after `"apps.usermanager",`.
2. `config/settings/base.py`: add `"apps.access.context.ActorMiddleware",` to `MIDDLEWARE` right after
   `"django.contrib.auth.middleware.AuthenticationMiddleware",`. Without it, changes made on a page are
   recorded with no actor (as `system`); nothing else breaks.
3. If your `apps/smallstack/site_urls.py` diverged from upstream, add
   `path("access/", include("apps.access.urls")),` beside the User Manager's include.
4. `make migrate`. This creates two tables and SmallStack's five shipped groups (Access reviewer, User
   manager, Log reader, Approver, Token manager), each with its permissions and no members. Their
   creation is itself recorded as the first events.

**Then look at the overview once.** It will likely report findings on day one (more superusers than
needed, dormant accounts, permissions granted directly). Those describe your existing data, not a
regression; the page says what to do about each.

**The User Manager now asks for Django's user permissions.** Creating an account at
`/smallstack/manage/users/` needs `accounts.add_user`, editing one (including the staff and active
flags, a reset link and an unlock) needs `accounts.change_user`, and deleting needs
`accounts.delete_user`; only a superuser may change a superuser's account. Staff without those
permissions still see the pages, read-only. If people on your team managed accounts there with the
staff flag alone, add them to the shipped **User manager** group (`add_user` + `change_user`) — or
give `delete_user` directly to whoever should delete accounts — before you deploy.

**Inviting by email now asks for the same permission.** `/smallstack/accounts/invite/` needs
`accounts.add_user`, and ticking *Grant staff access* there also needs `accounts.change_user`. The
same goes for the *Staff* box on the User Manager's create page and Explorer's user create form: an
`add_user` holder without `change_user` creates non-staff accounts only. Staff
who sent invites with the staff flag alone belong in the **User manager** group.

**Adding someone to a group now needs every permission the group grants.** On the Access pages, REST,
approvals and the CLI, an actor holding `accounts.change_user` may add a member only to a group whose
permissions they hold themselves (superusers: any group). Removal is unchanged.

**Explorer now asks for model permissions on accounts, groups, permissions, API tokens, the change
history and the Access app's models, even with `SMALLSTACK_EXPLORER_MODEL_PERMISSIONS` off.** A staff
account that browsed or edited those in Explorer with no permissions now gets a 403 there. Give the
people who should keep that access the shipped group that fits (User manager, Token manager, Log
reader, Access reviewer) or the `view_*` / `change_*` permissions directly. A ModelAdmin's
`explorer_model_permissions = False` no longer turns the check off for these models. Explorer also
follows a ModelAdmin's own `has_*_permission` overrides now, so a ModelAdmin that refuses deletes
refuses them in Explorer too, and an API token's owner is read-only once the token exists.

**Explorer also asks those overrides per row.** For each row's edit and delete (the buttons, the
edit and delete pages, bulk actions, REST and MCP), Explorer calls the ModelAdmin's
`has_change_permission(request, obj)` / `has_delete_permission(request, obj)` with the row, as Django
admin does, whatever `SMALLSTACK_EXPLORER_MODEL_PERMISSIONS` says. Check your own ModelAdmins: one
that overrides either method with a rule on `obj` now has it enforced in Explorer, and one that just
returns `super()...` brings Django's model-permission check with it, so staff without
`change_<model>` / `delete_<model>` lose edit or delete on that model in Explorer. If a rule was only
meant for Django admin, check `request.resolver_match.namespace` or move it to `get_readonly_fields()`;
if staff need the access, grant the permission. A method that raises refuses (fails closed).

**Minting an API token for someone else now needs `smallstack.add_apitoken`.** At
`/smallstack/tokens/create/`, staff without it mint only for themselves. With it (the shipped **Token
manager** group), they may pick an active non-superuser holding no permission they lack; only a
superuser mints for a superuser or chooses the `auth` level. If someone on your team minted tokens for
service accounts, put them in Token manager, or have a superuser mint those.

**Revoking someone else's API token now needs `smallstack.change_apitoken`.** (The Access user
page's *Revoke tokens & sign out* also accepts `accounts.change_user`, the User manager's, since that
role can deactivate the account anyway; it can't be used on your own account.) Anyone still revokes
their own; staff who revoked other accounts' tokens with the staff flag alone belong in **Token
manager**, and only a superuser revokes a superuser's token. Every revoke is now a `token_revoked`
access event; if you recorded revocations yourself, you now record them twice.

**The `/api/auth/` account endpoints are bounded by the token's owner.** An auth-level token now needs
an owner who is active staff holding `accounts.change_user` to update, deactivate or reset a password
(and `accounts.add_user` to register); only a superuser's token changes a superuser. A server that
manages accounts with an auth-level token owned by a plain staff account gets 403: put that account in
the shipped **User manager** group. A token's `access_level` can no longer be edited after it is made;
mint a new token instead.

**Changing another account's password, email or username needs every permission that account holds.**
The User Manager (edit and *Send link*), `/api/auth/users/<id>/password/`, a `PATCH` of `email` on
`/api/auth/users/<id>/`, Django admin's password form and user form, and Explorer's user form now refuse
it (with the missing permissions named) unless the actor holds all of the account's permissions or is a
superuser. A User manager can still edit the name and the staff and active flags of a wider account.
Have a superuser (or someone holding the account's permissions) reset the passwords of privileged
accounts; a server that rotates service-account passwords over the API needs a token owner holding
everything those accounts hold.

**Reading accounts, access and other accounts' tokens now needs a `view` permission, not just staff.**
The Access pages, REST reads and MCP read tools, the User Manager's list and pages (not its Timezones
dashboard, which stays open to staff and shows names and time zones only), `GET /api/auth/users/` and user search hits need `accounts.view_user`; seeing other
accounts' API tokens on the Token Manager needs `smallstack.view_apitoken` (everyone still sees their
own). Superusers are unaffected. **Staff who relied on the staff flag to read these get a 403** (and no
longer see the Access and Users links): put auditors in **Access reviewer**, people who manage accounts
in **User manager**, and people who look after tokens in **Token manager** before you deploy. A script
reading `/smallstack/api/access/` or `/api/auth/users/` needs its token's owner to hold `view_user`. A
custom group that should read these needs those permissions added.

**Reset and invite tokens are redacted from the activity log and the captured logs.** Until now
`RequestLog.path` held every opened password-reset and invite link in full, readable by any staff
account at `/smallstack/activity/`. `make migrate` runs `activity.0005` and `telemetry.0002`, which
replace the token in rows already stored (`/accounts/reset/MQ/***/`); nothing to configure. **The
migration does not invalidate the links themselves.** A reset or invite link issued before the upgrade
stays valid until it is used or expires (`PASSWORD_RESET_TIMEOUT`, one day in SmallStack's settings), and anyone who
read it from the log before the upgrade can still use it. If staff you don't fully trust could read the
activity log, rotate: ask the holders of privileged accounts to change their password (that voids every
outstanding link for the account), or wait out `PASSWORD_RESET_TIMEOUT` before relying on the fix. Copies
of the log outside the database (backups, exported CSVs, a log shipper) are not touched. A URL parameter
of your own that carries a one-time credential should be named `token`, so the request log redacts it.
**If you keep your own `gunicorn.conf`,** add `logger_class = "apps.smallstack.gunicorn_logging.RedactingLogger"`
to it: without it the server's access log (stdout, `kamal app logs`) keeps printing reset links in
full. A proxy in front (kamal-proxy, nginx, a CDN) logs paths itself; limit who reads those logs.

**If your project records access changes itself** (a signal on `user.groups`, a custom audit of the
staff flag), it now does so twice; keep yours only if it records something these events don't.

---

## v0.31.0 — CRUDView pages write their own audit entries

**Who is affected:** a CRUDView that records its web writes itself: `AuditMixin` added through
`view_mixins`, or a `log_action()` call in `on_form_valid` or `on_delete`.

**What changed.** The generated create, edit and delete pages now write the `LogEntry` for each
write, as REST, MCP, `sc` and the bulk views always did. Your own call now duplicates it.

**Migration.** Remove the `AuditMixin` from `view_mixins`, or the `log_action()` call from the hook.
To find them: `grep -rn "AuditMixin\|log_action(" apps/ | grep -v tests`. A hook that logs something the
framework doesn't (a custom message, a related object) can stay.

**Also new, nothing to migrate:** `model_permissions = True` (Django model permissions on every
surface, off by default), `SMALLSTACK_EXPLORER_MODEL_PERMISSIONS` for Explorer (off by default),
`enable_history = True` for a per-row History page (on for Explorer models), and a delete confirmation
that lists what cascades. A custom `object_confirm_delete.html` keeps working; include
`smallstack/crud/includes/delete_summary.html` in it to show the cascade.

---

## v0.30.3 — SmallStack's loggers are named by module

**Who is affected:** anything keyed on SmallStack's logger names: a `LOGGING` entry of your own, a log
alert or saved search, a `grep smallstack.mcp` in a runbook, `TELEMETRY_CAPTURE_LOGGERS`.

**What changed.** The framework apps logged as `smallstack.<app>` (`smallstack.webhooks`,
`smallstack.mcp.views`, …). They now use `logging.getLogger(__name__)`, so the names are module paths:
`apps.webhooks.services`, `apps.mcp.views`, `apps.mcp.oauth_views`. The `apps` logger already configured in
settings covers them all. MCP's own entry (INFO, so it doesn't log every tool it registers) is now
`apps.mcp`. A `smallstack` logger is still configured, for code of your own written to the old convention.

**Migration.**

- In your `LOGGING`, rename a `smallstack.mcp` entry to `apps.mcp`, and any other `smallstack.<app>` entry
  to `apps.<app>`.
- Update log searches and alerts the same way; old records in `/smallstack/logs/` keep their old names.
- Your own code on `getLogger("smallstack.…")` keeps working; `getLogger(__name__)` is the convention.

## v0.30.3 — the design tokens move to `core.css`; embeds on your own theme

**Who is affected:** forks that edited token values in `static/smallstack/css/theme.css`, and projects
whose own base template (not `smallstack/base.html`) shows SmallStack embeds.

**What changed.**

- The `:root` and `[data-theme="dark"]` custom properties and `.sr-only` moved from `theme.css` to a new
  `core.css`, which `theme.css` imports first. The drill-down modal, help-bubble and stat-list rules moved
  to the end of `components.css`. Pages on `smallstack/base.html` load the same CSS as before (computed
  styles checked unchanged).
- New tags in `theme_tags`: `{% smallstack_assets %}` (head) and `{% smallstack_modal %}` (end of body).

**Migration.**

- **Edited tokens in `theme.css`?** The merge conflicts there. Keep upstream's `theme.css` and redo your
  edits in `core.css`, or better, in a palette (`docs/skills/modify-palettes.md`), which upgrades never touch.
- **Embeds on your own base template:** add the two tags (see Step 2 of `adding-your-own-theme.md`). Remove
  any `{% include "smallstack/includes/stat_modal.html" %}` you added by hand; `{% smallstack_modal %}`
  renders it once.

## v0.30.2 — a theme built from the theming guide doesn't save the light/dark choice

**Who is affected:** projects with their own base template (Bootstrap, Tailwind, a bought theme) built
from `adding-your-own-theme.md` or `theme-scenarios.md`. Pages on `smallstack/base.html` are fine.

**Symptom.** A signed-in user toggles to light on one of your pages; the next page load is dark again.
The guide's config left out the URLs `theme.js` saves to, so the toggle changed only the browser's copy,
and the profile's saved theme wins on load.

**Migration.** Copy the two script blocks from the guide's Step 2 into your base template:

- `theme-init.js` in `<head>`, with `data-user-theme` / `data-user-palette` so a new browser paints the
  saved theme first.
- `config.js` with `data-theme-url="{% url 'theme_preference' %}"` and
  `data-palette-url="{% url 'palette_preference' %}"`, then htmx and `theme.js`. Keep
  `hx-headers='{"X-CSRFToken": "{{ csrf_token }}"}'` on `<body>`; the save is a POST.

Either replaces an inline `<script>` theme block, which the CSP refuses anyway unless you kept the
`'unsafe-inline'` stopgap. `grep -rn "window.SMALLSTACK = {" templates apps` finds an old setup.

## v0.30.1 — SmallStack's demo pages move to `apps/showcase`; error pages become app defaults

**Who is affected:** every project, once. This is the merge that stops `apps/website/`, the error
pages and `README.md` conflicting on every later release.

**What changed.**

- The demo pages left `apps/website/` for a new app, **`apps/showcase/`** (namespace `showcase`):
  about, getting started, prompts, both platform pages, the starter pages, `/components/` and the
  public `/search/`. Their URLs are unchanged; their names went from `website:about` to
  `showcase:about` (and so on). Their templates and static moved with them (from
  `templates/website/`, `templates/starter*`, `smallstack/pages/{about,getting_started,starter}_*`
  and `static/website/` + `static/starter/`). `apps/website/` keeps the home page, `base.html` and
  the chart card types (`dashboard_cards.py`).
- The 400/403/404/500 pages moved from `templates/` to `apps/smallstack/templates/`, and
  `errors.css` to `static/smallstack/css/templates/errors.css`. A `templates/404.html` of your own
  now overrides the default without upstream ever shipping that path.
- `README.md` is short and stable; SmallStack's description is `docs/smallstack.md`.

**Migration.**

- **Conflicts on files you rewrote** (`apps/website/views.py`, `urls.py`, `templates/website/*.html`,
  `templates/40x.html`, `README.md`): keep yours. Upstream deleted or shrank them; nothing you keep
  there is overwritten again.
- **Links to the moved pages:** `grep -rnE "website:(about|getting_started|prompts|platform_|starter|components|search)" apps templates`
  finds any left in your own templates. Point them at `showcase:…`, or use
  `{% url 'showcase:about' as u %}{% if u %}…{% endif %}` so they survive deleting the app.
- **Your own error pages** linking `website/css/templates/errors.css`: point them at
  `smallstack/css/templates/errors.css`.
- **Don't want the demo pages:** delete `apps/showcase/`, `"apps.showcase"` from `INSTALLED_APPS`
  and its `include()` from `config/urls.py`. Keep them out on later merges (the conflict table in
  `docs/skills/integration-workflow.md` says how).

## v0.30.1 — a dataset filter value that won't parse is refused

**Who is affected:** code or links that send a dataset a flat filter it can't read:
`?created_at__gte=2026-13-45`, an unknown `__period` key, a non-number on a numeric column.

**What changed.** Such a value used to be dropped, so the request returned every row. It now
raises `ValueError` from `rows()`/`series()`/`scalar()`/`cells()`, a 400 over REST, and the
dataset browser shows no rows with "These filters can't be applied". A blank value still means no
filter.

**Migration.** Check callers that build filter values themselves; `Dataset.filter_problems(filters)`
lists what a set of filters would refuse without running a query. Each schema filter's `lookups`
names the suffixes it takes.

## v0.30.0 at a glance — what changes a build coming from 0.29

Each line is one thing to check. The sections below have the details.

- **CSP: `script-src` has no `'unsafe-inline'`.** Inline `<script>` blocks and `on…=` handlers in
  your own templates stop running. See *inline scripts are blocked* below.
- **A new app, `apps.dashboards`, is in `INSTALLED_APPS`:** a nav item (on by default), MCP tools,
  14 migrations, and the shipped defaults synced after every migrate. See *dashboards arrive* below.
- **Webhooks get their own queue and worker:** `webhooks` in `TASKS`, `WORKER_WEBHOOKS` in the
  entrypoint, `SMALLSTACK_WEBHOOK_QUEUE`.
- **Invite and sign-in-code emails are queued;** `EMAIL_TIMEOUT` now defaults to 10 seconds.
  `SMALLSTACK_ACCOUNTS_EMAILS_INLINE` keeps the old in-request send.
- **Cards over a dataset carry their own source** (migration `0012_card_sources`), and only
  administrators change a dashboard's address.
- **New settings, all with working defaults:** `SMALLSTACK_DASHBOARDS_ENABLED`,
  `SMALLSTACK_DASHBOARD_DEFAULTS_SYNC`, `SMALLSTACK_ACCOUNTS_EMAILS_INLINE`,
  `SMALLSTACK_WEBHOOK_QUEUE`, `SMALLSTACK_FEEDS_MAX_CONCURRENT_FETCHES`,
  `HEARTBEAT_MAX_CONCURRENT_CHECKS` (8, endpoint checks probed in parallel) and
  `HEARTBEAT_RUN_DEADLINE_SECONDS` (50, a probe still running this long counts as down).

## v0.30.0 — inline scripts are blocked

**Who is affected:** any project whose own templates carry an inline `<script>` block or an
`onclick="…"` (or any `on…=`) handler.

**What changed.** The CSP's `script-src` is `'self'` with no `'unsafe-inline'`, in settings and on
the API docs pages. The browser refuses inline code and logs the blocked line in the console; the
page still renders, so the symptom is a control that does nothing. Every SmallStack template moved
its code to static files. Four tests guard the policy: `test_csp_script_src_allows_no_inline_script`
and the inline script, handler and `<style>` sweeps in `apps/smallstack/test_template_hygiene.py`.

**Migration.**

- **Size it.** From v0.30.1, `manage.py template_hygiene` lists every inline script,
  handler and style block by file and line. On 0.30.0 itself, grep:

  ```bash
  grep -rnE --include='*.html' '<script\b[^>]*>' apps templates \
    | grep -vE 'src=|type="(application/(ld\+)?json|text/template|importmap)"'   # inline blocks
  grep -rnE --include='*.html' " on[a-z]+=[\"']" apps templates                  # handlers
  ```
- **Move them** as `docs/skills/templates.md` describes: scripts to static files with server values on
  data- attributes, handlers to `data-confirm` / `data-autosubmit` / `data-ss-action`.
- **Stopgap:** add `"'unsafe-inline'"` back to `CONTENT_SECURITY_POLICY["DIRECTIVES"]["script-src"]`.
  On 0.30.0 the four tests above then fail, because they sweep your templates too; skip them in your
  `conftest.py` until you take v0.30.1. From v0.30.1 they follow the policy in
  force: with the stopgap, only SmallStack's templates are swept, and the settings test skips.
- **A step between:** django-csp's nonce (`csp.constants.NONCE` in `script-src`,
  `nonce="{{ request.csp_nonce }}"` on a block you can't move yet). A browser that sees a nonce
  ignores `'unsafe-inline'`, and a nonce can't cover an `on…=` handler, so move the handlers first.

## v0.30.0 — dashboards arrive (a new app in `INSTALLED_APPS`)

**Who is affected:** every project, since `apps.dashboards` is in the bundled `INSTALLED_APPS`.

**What changed.** The app (label `smallstack_dashboards`) adds metrics, dashboards, reports, goal
lists and playlists at `/smallstack/dashboards/`, a nav item, MCP tools, and 14 migrations. After
every migrate it creates and updates the defaults apps ship (`dashboard_defaults.py`), never
overwriting an edited one. With it installed, the `/smallstack/` page is an editable dashboard.

**Migration.**

- Merging your own `INSTALLED_APPS`: keep `"apps.dashboards"` and run `make migrate`.
- Don't want it yet: set `SMALLSTACK_DASHBOARDS_ENABLED=False`. The nav item, routes and MCP tools go
  away, while the app stays installed so turning it on later needs no schema change.
- Don't want the defaults synced on migrate (a deploy that migrates on boot, say): set
  `SMALLSTACK_DASHBOARD_DEFAULTS_SYNC=False` and run `manage.py dashboard_defaults` when you choose.

## v0.30.0 — webhooks get a queue and a worker of their own

**Who is affected:** deployments using the bundled `docker-entrypoint.sh`, and
projects that override `TASKS`.

**What changed.** Outbound webhook deliveries run on a new `webhooks` task
queue when `TASKS` lists it (the bundled `base.py` does). The entrypoint now
starts one extra inline worker for that queue (`WORKER_WEBHOOKS`, default 1),
and the main worker skips it. That is one more Python process in the web
container, roughly 60 to 80 MB.

**Migration.**

- Your own `TASKS` setting without `webhooks`: nothing breaks, deliveries stay
  on `default`. Add `"webhooks"` to `QUEUES` to get the isolation.
- Tight on memory: set `WORKER_WEBHOOKS=0` to run everything on one worker,
  as before.
- A separate worker role or container with `--queue-name "*"` still delivers
  webhooks. To isolate them there, see the commented examples in
  `config/deploy.yml` and `docker-compose.yml`.

## v0.30.0 — invite and sign-in-code emails are queued; SMTP times out

**Who is affected:** production deployments that send staff invites or use
passwordless sign-in (`SMALLSTACK_PASSWORDLESS_LOGIN`) and run **no task
worker** — `WORKER_INLINE=false` with no separate worker role.

**What changed.** These two emails used to be sent inside the request, so a
slow mail server held a web thread while the user waited. They are now queued
on the `email` task queue, like the welcome, runbook and approval emails. With
no worker they are never sent. Separately, `EMAIL_TIMEOUT` now defaults to 10
seconds; unset used to mean no timeout at all.

**Migration.**

- Run a worker that drains `email` (the default container already does), or
  set `SMALLSTACK_ACCOUNTS_EMAILS_INLINE=True` to keep sending in the request.
- If your mail server legitimately needs longer than 10 seconds, set
  `EMAIL_TIMEOUT`; `0` restores the old no-timeout behaviour.
- `send_invite_email(request, user, inviter)` keeps its signature.
  `send_login_code_email(request, user, code)` still sends immediately; the
  passwordless view now calls `send_login_code(request, login_code)` instead.

## v0.30.0 — a chart filters a dataset of its own; a metric goes on a single stat

**Who is affected:** any project with dashboard cards, and any app that
registers a `ComponentType` of its own (a chart) or writes cards over REST or
MCP.

**What changed.** A card that draws data has one of two sources. **A dataset
it filters itself:** `dataset` + `filter_tree` + `agg`/`measure` +
`period_field`, the definition a metric holds, kept on the card (new
`Component` fields, and the same keys on a dashboard cell). **A saved
metric:** `metric`, now only on a design whose `single_value` is true (the
single stat): a metric is a filtered result rolled up to one number, for
goals and thresholds, and a chart needs the rows. A metric with no dataset to
filter (entered by hand, a rate) may still be charted as it is. Saving a
grouped stat, a pie, ranked bars or a trend over a dataset metric is refused
on every surface, with the fields to give it instead.

`smallstack_dashboards.0012_card_sources` copies each metric's definition into
every chart and grouped card that was bound to one (saved cards and dashboard
cells), with the metric's format, unit and colour rules as the card's own
`options.style` / `options.thresholds` where the card had none. **Those cards
keep drawing the same thing, and no longer follow later edits to the metric.**
Deleting the metric no longer removes them.

**Migration.**

- A custom card type's `build` already received `ctx.metric`; it now receives
  the card's source as a `Metric` either way (an unsaved one for a card's own
  source, `components.is_inline`). Nothing to change for evaluation.
- Any rows link a `build` draws must come from `components.rows_url(ctx, …)`
  (or `ctx.rows_url`), not `reverse("dashboards_metric_rows", key=…)`: a
  card's own source has no metric page, so its rows open by its place on the
  dashboard (`d/<slug>/cards/<cell_id>/rows/`) or, unsaved, through
  `dashboards/preview-rows/`.
- Agents and REST clients that create charts or grouped cards send `dataset`,
  `filter_tree`, `agg`, `measure` and `period_field` instead of `metric`
  (`card_preview` says so). Reading a dashboard's values, a card with its own
  source answers `dataset` where it answered `metric`.
- **Add to goals** needs a single stat over a metric; a stat with its own
  filter is saved as a metric first.

## v0.30.0 — only administrators change an address

**Who is affected:** staff (or their API tokens and agents) who change a dashboard's, report's,
playlist's or goal list's `slug`.

**What changed:** only a superuser or a member of the `admin` group may change an existing
address. Anyone else's change is refused on every surface (the settings page, REST and MCP) with a
validation error. Plain staff used to be able to.

**Migration:** add those people to an `admin` group, or have a superuser make the change. A
changed address doesn't redirect, so links and embeds by the old slug stop working either way.

## v0.28.0 — `can_update` / `can_delete` now gate writes, not just buttons

**Who is affected:** any CRUDView that overrides `can_update(obj, request)` or
`can_delete(obj, request)` *and* relies on the default `check_object_permission`.
If you never override those hooks, nothing changes.

**What changed.** Those hooks used to decide only which buttons render on the
detail and list pages; REST, MCP and the bulk views consulted them, but the
HTML edit and delete views did not, so a CRUDView that implemented `can_update`
and stopped there still accepted a non-owner's POST to `…/edit/`. The default
`check_object_permission` now calls `enforce_write_hooks(obj, request)`, which
raises `PermissionDenied` (403) on the edit and delete routes for any method,
and on every non-GET request, unless the matching hook returns True.

**Migration.**

- If a hook returned False **only to hide a button** while the write was meant
  to stay allowed, that write is now refused. Either let the hook return True
  and hide the button in the template, or move the cosmetic rule out of the
  hook — the hook's name always promised the stricter meaning.
- If you override `check_object_permission` for a read-side rule (ownership,
  tenancy) and want the new write gate too, call
  `cls.enforce_write_hooks(obj, request)` at the end of your override. An override
  that does not call it keeps the old behaviour.
- The calendar's `EventCRUDView` is the upstream example: `can_update` says
  "author or staff" and the framework default now enforces it on every surface.

---

## v0.25.1 — `enable_rss` removed; feeds are a publishing surface

**Who is affected:** any CRUDView that set `enable_rss = True`, any `rss_*`
attribute, or overrode `rss_item_extra()`. Nothing in upstream did; the blog
and the status page were already curated feeds. If you never touched these,
nothing to do.

**What changed.** The one-flag model feed (`apps/feeds/model_feed.py`) built
its items from `model.objects.all()` and never applied `get_list_queryset` or
`search_visibility`, so a single flag could syndicate drafts and other
tenants' rows to an anonymous URL. Rather than keep a seam that is unsafe on
exactly the models people want to syndicate, it is gone. Setting `enable_rss`,
any `rss_*` attribute or `rss_item_extra` on a CRUDView now raises
`ImproperlyConfigured` at import, so a stale copy fails loudly at startup
instead of quietly serving an unscoped feed.

The engine is unchanged: `Feed`, `FeedItem`, `register_feed`, `render_feed`,
the `/feed/<slug>.rss|atom` routes, access tiers, token auth, the collector.

**Migration** (10–20 lines per feed):

```python
# before
class ReleaseView(CRUDView):
    model = Release
    enable_rss = True
    rss_slug = "releases"
    rss_access = SearchAccess.ANONYMOUS
    search_display = "title"
    search_subtitle = "summary"
    def rss_item_extra(self, obj):
        return {"enclosures": [...]}

# after — apps/<app>/feeds.py
from apps.feeds import Feed, FeedItem, register_feed

class ReleasesFeed(Feed):
    slug = "releases"                        # same slug → same URL, subscribers notice nothing
    title = "Releases"
    access = SearchAccess.ANONYMOUS

    def items(self, request):
        qs = Release.objects.filter(published=True).order_by("-published_at", "-id")[:50]
        for obj in qs:                        # ← scope it; this is the step the flag never did
            yield FeedItem(
                title=obj.title, link=obj.get_absolute_url(),
                unique_id=f"app.Release:{obj.pk}",   # keep the old GUID scheme
                description=obj.summary, pubdate=obj.published_at,
                extra_kwargs={"enclosures": [...]},
            )

# apps/<app>/apps.py  ready():
register_feed(ReleasesFeed())
```

Attribute map: `rss_slug`→`slug`; `rss_feed_title`/`rss_feed_description`→
`title`/`description`; `rss_access`→`access`; `rss_limit`/`rss_ordering`→ the
slice and `order_by` in `items()`; `rss_title_field`/`rss_description_field`/
`rss_date_field`/`rss_author_field`→ the `FeedItem` kwargs;
`rss_item_extra()`→`extra_kwargs=`. The full recipe, including per-runtime-object
feeds rendered from your own view, is in `docs/skills/rss.md`.

**Positioning.** Feeds moved from the "integration hub" story to "publishing"
across the README, the shipped site and the skills: feeds are for readers,
podcast apps and the tools that subscribe on their own terms; integrations you
own use webhooks, the REST API and MCP. The collector (`register_feed_source`)
stays, filed under integrations as the way to pull in sources that only speak
RSS.

---

## v0.23.0 — task reliability: lost-task reaper + retries

Run `make migrate`. It applies **five** migrations.

This note deliberately does **not** name the release you are coming from. A version is only a
proxy for "which migrations you already have", and the proxy goes stale every time `main`
releases — it has already gone stale twice in this document while the feature was in review.
Migration ids don't drift. So the state these five assume is:

- `apps/tasks` has **no** migrations applied — it had none at all before this feature; and
- `scheduler` is at **`0003_scheduledjob_auto_retired`**.

That is every release before this one. Confirm with
`manage.py showmigrations tasks scheduler`; if it matches, the list below is what you get.

| Migration | What it does |
|---|---|
| `tasks.0001_initial` | The first models in `apps/tasks`: `WorkerHeartbeat`, `TaskAttempt` |
| `tasks.0002_worker_incarnation` | Keys worker liveness to a process, not to `--worker-id`. **Not additive — see below** |
| `tasks.0003_late_completion_marker` | Records a chain that executed more than once. Additive |
| `tasks.0004_widen_worker_id` | Widens `worker_id` to 128 so a worker identity cannot be silently truncated. Additive |
| `scheduler.0004_max_retries_live` | `ScheduledJob.max_retries` help text + validator. No DDL |

> **`tasks.0002_worker_incarnation` deletes rows.** It is the only destructive operation in
> this release. Its `RunPython` empties `tasks_workerheartbeat`, because pre-upgrade rows are
> keyed on the operator's `--worker-id` label and would match a pre-upgrade task's recorded
> claimant *exactly* — so a row that happened to carry `stopped_at` would cause that task to be
> failed as `WorkerLost` the instant the migration landed, even if it were still running.
> Emptying the table sends every pre-upgrade claim down the conservative
> `SMALLSTACK_TASKS_ORPHAN_SECONDS` path instead. Nothing of value is lost: the table is
> ephemeral liveness state that the reaper already prunes on a timer, any worker running during
> a migration is being restarted anyway, and the next heartbeat writes a fresh row. **Stop your
> workers before migrating** if you want the transition to be boring.

You don't need to change any code. Check the table if one of these applies to you.

| If you… | What changes | What to do |
|---|---|---|
| Run `manage.py db_worker` anywhere | It's now SmallStack's `db_worker`, which replaces django-tasks-db's. It takes the same arguments and adds a worker heartbeat plus a reaper for tasks whose worker died | Nothing. To opt out, set `SMALLSTACK_TASKS_HEARTBEAT_ENABLED=False`. |
| Have your **own** `db_worker` command in an app | Django uses the first app in `INSTALLED_APPS` that defines it | If your app comes before `apps.tasks`, yours wins and you get no heartbeat. Subclass `apps.tasks.management.commands.db_worker.Command` instead. |
| Replaced or edited `apps/tasks/tasks.py` | Upstream's email tasks now carry `@retry_policy(max_attempts=3, retry_on=(OSError,))` | When you merge, keep the decorators if you want SMTP errors retried. Keep `send_email_task` itself, because the scheduler and approvals import it. |
| See tasks go `FAILED` with `apps.tasks.exceptions.WorkerLost` | Their worker died mid-run. Before this change they would have stayed `RUNNING` forever | Expected. Add `@retry_policy` to tasks that are safe to repeat if you want them re-run. |
| Poll a task's first result id to learn its outcome | With retries, a later attempt is a **new** result | Use `apps.tasks.reliability.chain_outcome(result_id)` to follow the chain. |
| Pass `--worker-id` to `db_worker` | It is now an operator **label**, not the worker's identity. Each process appends its own token, so `DBTaskResult.worker_ids` holds `<label>#<token>` and `WorkerHeartbeat` has one row per process | Nothing. A stable `--worker-id` is now safe and is the recommended way to label a worker — previously it made a restarting worker hide the task its predecessor abandoned. |
| Parse `DBTaskResult.worker_ids` yourself | Entries are now `<label>#<token>` rather than the bare `--worker-id` | Match on the `WorkerHeartbeat.label` column, or split on the last `#`. |
| Run `manage.py check` in CI | Four new warnings can fire: `tasks.W001` (another app's `db_worker` shadows ours), `W002`/`W003` (`LOST_AFTER_SECONDS` under three heartbeats), `W004` (`USE_TZ = False` stops the reaper) | None fire on shipped defaults. Each names the misconfiguration and what it costs. |
| Care whether a task ever runs twice | A worker paused past `SMALLSTACK_TASKS_LOST_AFTER_SECONDS` mid-task is reaped and replaced, then may finish anyway. The late result wins, and the double execution is **recorded** (`TaskAttempt.parent_completed_at`, the run message, a WARNING) rather than prevented | Make such tasks idempotent. This is not new behaviour in the engine — it is newly *visible*. |
| Alert on ERROR-level log lines | With django-tasks-db 0.13, Django logs every `FAILED` attempt to `django.tasks` at ERROR, including attempts that `@retry_policy` will retry | Alert on a chain's final outcome (the scheduler's failure email, or `chain_outcome(...)`), not on per-attempt ERRORs. |
| Set `ScheduledJob.max_retries` on a task with no `@retry_policy` | It retries what the task **raises**, but will not re-run an attempt whose worker died | Add `@retry_policy(retry_lost=True)` to the task if repeating it after a worker death is genuinely safe. |

---

## v0.22.0 — the `mcp` SDK is no longer a dependency (check your own imports)

SmallStack **implements the Model Context Protocol itself** — the JSON-RPC
envelope, `initialize` / `tools/list` / `tools/call` dispatch, and OAuth are
plain Django in `apps/mcp/views.py`, served by gunicorn like every other route.
The `mcp` PyPI package was a declared dependency for exactly one thing: a
singleton `mcp.server.lowlevel.Server` in `apps/mcp/server.py` that nothing
ever read. It has been removed.

**Nothing about the MCP surface changes.** Your tools, `@tool`, `TOOL_REGISTRY`,
`current_context()`, `/mcp`, the OAuth flow, `mcp_doctor` and Claude Desktop /
Connectors all behave exactly as before. `MCP_SERVER_NAME` is still honoured
(it's reported in the `initialize` response).

| If you… | What happens | What to do |
|---|---|---|
| Only use SmallStack's `@tool` / CRUDView `enable_mcp` | Nothing | Nothing. You get a smaller install: **20 packages** drop out, including `pydantic`, `starlette`, `uvicorn`, `sse-starlette`, `httpx2`, `jsonschema`, `pyjwt[crypto]`, `opentelemetry-api`, `anyio` and `cryptography` — several of which are ASGI machinery SmallStack never runs. |
| `import mcp` anywhere in **your** code | It kept working only because SmallStack installed the SDK for you. After this upgrade a **clean install** no longer has it | Declare it yourself: add `mcp>=2.3` to your own `pyproject.toml` dependencies and re-lock. |
| Imported `mcp_server` from `apps.mcp.server` | That name is gone | Nothing to migrate — the object was never wired to anything. Delete the import. |
| Script against `mcp_doctor --json` | The `"mcp package"` row is gone | Drop it from any parsing. The checks that describe the live surface — `Settings`, `Server registry`, `URL conf`, `Tokens`, and the end-to-end self-test — are unchanged. The removed row only verified that its own dependency was importable. |

The catch worth knowing: a stray `import mcp` in your code will keep working in
any existing virtualenv that still has the package lying around, and fail only
when someone does a clean install. If you're unsure, check with
`grep -rn "^import mcp\|^from mcp" your_app/` before deploying.

## v0.21.0 — 2026-09-13 audit fixes (behaviour tightened, no code changes required)

These are security/correctness fixes. Most projects need to do nothing; check the list only if
you see one of the symptoms.

| Symptom after pulling | Cause | What to do |
|---|---|---|
| A REST `GET/PATCH/DELETE /api/<base>/<pk>/` (or bulk endpoint) now 404s | Those endpoints now apply your CRUDView's `get_list_queryset`, like the list endpoint and MCP already did | Nothing, if the row really shouldn't be visible to that user. If `get_list_queryset` holds list-only filtering (e.g. "hide inactive by default"), move that into the list view. |
| An MCP client gets `staff_required` | Staff-level tools now require the token's **user** to be staff, as REST does | Mark the user staff, or mint the token for a staff user. |
| A file under `/media/runbook/...` 404s | Runbook files are served only through their access-checked views | Use the runbook's own links. For your own gated uploads, add their folder to `SMALLSTACK_PRIVATE_MEDIA_PREFIXES`. |
| A webhook endpoint that answers with a redirect now fails | Redirects are no longer followed (SSRF protection) | Point the endpoint at the final URL. |
| A dataset `?format=csv` export returns 400 | Exports are capped at `SMALLSTACK_DATASET_CSV_MAX_ROWS` (50,000) | Filter or page with `limit`/`offset`, or raise the setting. |
| Starting a log capture at WARNING/ERROR is refused | Such a window captures nothing beyond the baseline | Pick a lower level (DEBUG/INFO). |
| Gunicorn access-log lines no longer show query strings | Tokens can ride in query strings | Nothing; revert `access_log_format` in `gunicorn.conf` if you need them. |

If you deploy with your own crontab instead of `scripts/smallstack-cron`, add the three new
entries from it: the webhook tick (`POST /webhooks/tick/`), `run_retention`, and
`prune_webhook_receipts`. Run `make migrate` (one new runbook migration).

---

## v0.21.0 — approvals/notifications review (2026-09-25 → 09-26)

Mostly tightening, but **five changes are visible to an operator on the upgrade itself**.
Read those five before you deploy; the rest of the table is symptom-driven.

Run `make migrate`. Coming from **v0.20.1** — the only previously released version — you apply
**thirteen** migrations. Four of them touch data you already have:
`smallstack_notifications.0002_notification_subject_key_and_more` (schema),
`smallstack_notifications.0003_backfill_approvals_subject_key` (**data** — see hazard 4),
`scheduler.0003_scheduledjob_auto_retired` (schema), and
`webhooks.0004_alter_webhookreceiver_signature_header` (schema — see hazard 5).

The other nine create new tables and need no attention: `smallstack_approvals.0001_initial`,
`smallstack_notifications.0001_initial`, `smallstack_runbook.0011_document_image_server_named`, and
two each for the three scenario demos that shipped in v0.21.0–v0.21.1 only (see *Scenario demo
apps* below).

### Scenario demo apps (shipped in v0.21.0–v0.21.1; removed in v0.21.2)

v0.21.0 and v0.21.1 bundled the approvals **test vehicle**: `apps/demo_purchasing`,
`apps/demo_agentops` and `apps/demo_access`, plus `manage.py seed_approval_scenarios` and
`manage.py approval_scenario`. **v0.21.2 removes all three apps and their conditional
registration** — the base template ships framework only; the scenario harness lives in the QA
workspace where it came from.

If you cloned at v0.21.0/v0.21.1 and migrated, the demo tables and their `django_migrations`
rows are inert leftovers once you upgrade — drop them or ignore them. If you deleted the
directories yourself on those versions, v0.21.2 changes nothing for you. Skipping straight from
v0.20.x to v0.21.2 means the demos never touch your install at all.

### The five upgrade hazards

**1. A scheduled job may be disabled — on `migrate` *or* on any scheduler tick.**
`sync_code_jobs()` now reconciles in both directions: a `source=CODE` job whose
`@scheduled` spec is no longer registered is **disabled** (not deleted — run history stays
readable).

> **Where to look.** `sync_code_jobs()` does not run only during `migrate`. It also runs on
> the first scheduler tick of every process (`apps/scheduler/services.py`) and from the
> scheduler admin view — and the tick is the case that matters more, because a *worker* with
> a partially-failed import is exactly where the safety valves below earn their keep. If a
> job goes quiet, grep the **worker/tick** logs as well as the deploy log.

You will see a log line like:

```
scheduler: disabled 'Approvals: expire overdue requests' — no @scheduled spec declares it
  any more (will re-enable automatically if the spec returns)
```

*Why it fires:* the spec genuinely vanished — the feature was removed, or a registration
guard like `SMALLSTACK_APPROVALS_SWEEP_ENABLED=False` turned it off. Before this, such a flag
worked on a fresh database and did nothing on an existing install.

*What to do:* usually nothing. It is now **reversible**: the row is marked `auto_retired`, so
putting the spec back re-enables *and* reschedules it on the next sync. A job **you** disabled
by hand is never re-enabled (it carries no marker) — and now logs
`… is declared in code but disabled by an operator — leaving it off`, so "why isn't my job
running" is a one-line diagnosis. If a *partial* autodiscovery failure (an app's `tasks.py`
raising on import, an app temporarily out of `INSTALLED_APPS`, `migrate` run against a shared
database with a different settings module) would retire more than half your known code jobs,
the sync **refuses** and logs `scheduler: refusing to retire N code job(s) …` instead.
`source=UI` jobs are never touched.

**2. Inbound webhook verifiers: a contract narrowing has been undone.** The argument a
`@webhook_verifier` receives is now `apps.webhooks.hooks.CaseInsensitiveDict` — a real,
**mutable** `dict` subclass whose lookups ignore header-name casing.

All the ordinary `dict` mutations work and stay case-insensitive: `headers["x-foo"] = …`,
`headers.update({"x-foo": …})`, `setdefault`, `pop`, `del`. A differently-cased key replaces
the existing entry rather than shadowing it, and the original wire spelling is preserved.

*If — and only if — you pulled the intermediate working tree between these two fixes:* that
state passed Django's immutable `CaseInsensitiveMapping`, so a verifier doing the ordinary
`headers.pop("X-Smallstack-Signature", "")` raised inside the verifier, was swallowed, and
returned a bare `401 invalid signature` **on a correct credential**. It was never released, so
anyone upgrading from a tagged version never saw it; if you worked around it by rewriting your
verifier not to mutate, that workaround is now unnecessary but harmless.

*In all cases:* a verifier that raises still fails **closed**, but is now logged with a
traceback (`webhooks: verifier 'x' raised for receiver 'y' — treating the delivery as
UNVERIFIED`). If you were relying on that silence, expect ERROR lines — they are telling you
a verifier is broken.

**3. API-token prefixes no longer start with `-`.** `_generate_raw_key()` re-rolls on a
leading dash (no entropy cost), because ≈1.6 % of prefixes — 1 in 64, the base64url alphabet —
were being read by argparse as an option flag: `sc token revoke -AbC1234` →
`error: the following arguments are required: prefix`.

*What to do:* nothing for new tokens. **Existing tokens are not rewritten** — a `prefix` is
derived from a raw key nobody stores, so it cannot be re-rolled after the fact. If you hold a
pre-upgrade token whose prefix starts with `-`, revoke it with an explicit end-of-options
marker:

```
manage.py sc token revoke -- -AbC1234
```

Check your exposure with
`APIToken.objects.filter(prefix__startswith="-").count()`.

**4. The notification backfill changes your unread badge count.**
`smallstack_notifications.0003` is a **data** migration. It backfills `subject_key` on
`approvals.*` notifications created before `0002` (deriving the request pk from the row's
`url`), then **marks read** every unread "Approval needed" bell whose request has already
reached a terminal state.

> Read that scope precisely: pass 2 filters on the *requests* pass 1 touched, not on the
> individual rows it rewrote. So an unread bell created **after** `0002` — a second approver on
> one of those same decided requests — is marked read as well. That is the intended outcome (a
> decided request's bell is stale whenever it was written), but it is wider than "only rows the
> backfill rewrote".

*Why:* `resolve()` addresses rows *by* `subject_key`, so before this the stale-bell retirement
could only ever reach requests filed **after** the upgrade. On the reference install that left
105 of 105 unread `approvals.requested` rows permanently un-retirable, several of them
pointing at requests decided weeks earlier.

*What you will observe:* unread counts **drop** — that is the fix, not data loss. Nothing is
deleted; only `subject_key` and `read_at` are written, and only on
`kind__startswith="approvals."` rows with a parseable URL. Bells for **still-pending**
requests are left unread. The migration is idempotent, so it is safe to re-run as a one-off.
If you need the old unread state for an audit, snapshot the table before migrating.

**5. New webhook receivers expect a different signature header.**
`WebhookReceiver.signature_header` now defaults to **`X-SmallStack-Signature`** (was
`X-Signature`), via `webhooks.0004`. The old default never matched what SmallStack's own
outbound side signs, so a SmallStack↔SmallStack pairing rejected every delivery.

*What the migration does:* changes the **field default only**. Every existing receiver keeps
its stored value, so nothing you have configured changes behaviour.

*What to watch:* receivers created **after** the upgrade get the new spelling. If a
third-party sender signs `X-Signature`, set that receiver's `signature_header` explicitly
(staff UI, or `sc set webhookreceiver <pk> signature_header=X-Signature`). Check with
`WebhookReceiver.objects.values_list("name", "signature_header")`.

### Everything else — symptom-driven

| Symptom after pulling | Cause | What to do |
|---|---|---|
| A bookmarked or logged URL for a **UUID-pk** record now 404s | HTML detail/edit/delete routes are registered with typed converters (`<int:pk>` / `<uuid:pk>` / `<str:pk>`) so a non-matching segment 404s instead of reaching the ORM and raising `ValueError: Field 'id' expected a number` — a 500 for every CRUDView. Django's `uuid` converter accepts only the **canonical** dashed lowercase form, so `…/735E9A94-…/` (uppercase) and `…/735e9a94071b…/` (dashless) now 404 where they used to resolve | Rewrite such links to the canonical form (`str(uuid.UUID(value))`). Integer pks are unaffected — `/4/` and `/04/` both still resolve. Bulk-action `ids` are *not* affected: they are coerced via the model's own pk field, so all three UUID spellings are accepted there. |
| **An API token stops working the moment you deactivate its user** | `APIToken` now refuses a token whose user is `is_active=False`, on every surface (REST, MCP, feeds, OAuth), and approvals eligibility requires an active user too. Previously an offboarded account's un-revoked token kept reading the queue and **approving/rejecting**, recorded under their name | Nothing — this is the fix, and deactivating a user is now sufficient to cut their access. If you deactivate accounts as a *temporary* state and relied on their automation continuing, mint the token under a service account instead. |
| `NoReverseMatch` for `notifications:inbox` / an approvals URL after setting a master switch off | `SMALLSTACK_APPROVALS_ENABLED=False` / `SMALLSTACK_NOTIFICATIONS_ENABLED=False` now **un-mount** the app's URLs (the `SMALLSTACK_MCP_ENABLED` precedent), instead of leaving every endpoint live — including the decide POST — while killing only the fan-out | Guard your own `reverse()`/`{% url %}` references with the same switch. SmallStack's own templates and nav already are. |
| An unfamiliar inactive user named `system` appears in the user list | System-initiated audit entries (expiry sweep, scheduler retirement) need an author. The first such write creates one `is_active=False`, non-staff account named by `SMALLSTACK_AUDIT_SYSTEM_USERNAME` (default `system`) | Nothing. It cannot log in. Rename it with that setting before first use if `system` collides with a real account in your directory. |
| Filing an approval returns **429** `too_many_pending` | New `SMALLSTACK_APPROVALS_MAX_PENDING_PER_REQUESTER` (default 50) caps one requester's open requests **per kind**, so an agent in a retry loop can't fill the queue | Raise the setting, or have the client decide/cancel its open requests. `0` disables the cap. |
| No approval emails arrive in production, and the Approvals monitor is down | `SMALLSTACK_APPROVALS_EMAILS_INLINE` defaults to `DEBUG`, so **production requires a `db_worker` draining the `email` queue**. The previous "inline fallback" never actually fired: with the shipped `DatabaseBackend`, `enqueue()` does not raise, so mail queued silently and forever | Run a worker on the `email` queue, or set `SMALLSTACK_APPROVALS_EMAILS_INLINE=true` to send in-request (simple installs), or `SMALLSTACK_APPROVALS_EMAILS_ENABLED=False` if you don't use email. `SMALLSTACK_APPROVALS_EMAIL_BACKLOG_MINUTES` (15) tunes when the monitor complains. |
| A queue page load expires fewer overdue rows than you expected | Lazy expiry is now capped at `SMALLSTACK_APPROVALS_LAZY_EXPIRE_LIMIT` (25) per request, oldest first, and runs once per request rather than three times per page. One GET with 200 overdue rows previously ran 4,017 queries and fired 200 notifications plus 200 webhook deliveries synchronously | Nothing — the 5-minute sweep drains the rest. Raise the cap if you have no worker and want the page to do more of the work. |
| An MCP client's error handling stopped matching | Generated tool refusals now return `{"error": {"code", "message"}}` — `invalid_argument`, `not_found`, `not_permitted`, `validation_error`, `unsupported` — instead of a bare sentence, and a rejected create now sets the protocol `isError` flag (it previously returned `{"errors": …}` and read as success) | Branch on `error.code` instead of matching prose. Field-level detail moved to `error.fields`. |
| A fork that pins its own `MIDDLEWARE` loses notification read-on-arrival | New `apps.notifications.middleware.NotificationReadOnArrivalMiddleware` marks a row read only on a 2xx arrival, so a dead-end click can't silently eat the badge | Add the entry to your `MIDDLEWARE`. |
| A CRUDView's related-tab or field-preview route now returns 403/404 where it returned 200 | New `CRUDView.check_object_permission(obj, request)` is applied by the base to **all five** single-object surfaces (detail, edit, delete, field preview, related tab) plus REST detail/update/delete, the HTML and REST bulk actions, and the generated MCP tools | Nothing, if the row really shouldn't be reachable by that user — this closed a live cross-user leak. If you enforced ownership by overriding one generated base's `get_object`, move that check into `check_object_permission` so it covers all five. |
| `?status=pending` on the approvals queue returns fewer rows than before | The filter now selects the **effective** status (`actionable()` — pending minus overdue) so it agrees with the page's own "Pending" stat card, which was disagreeing by hundreds of rows | Nothing. Overdue-but-unswept rows are now found under `?status=expired`. |
| Your own CRUDView wants a filter whose stored column isn't the value the page reasons about | New `CRUDView.apply_filter(qs, field_name, value, request)` hook, honoured by the HTML list, the REST list and the generated MCP `list_*` tool | Optional. Return a queryset to take over one `filter_fields` entry, or `NotImplemented` for the default. |
| An MCP `get_*`/`update_*`/`delete_*` call that sent `pk` still works, and `id` now works too | Generated single-object tools accept `id` (the key `serialize()` actually emits) with `pk` as a permanent alias | Nothing. `delete_*` now returns both `id` and `pk`. |
| An MCP tool declared `requires_access="auth"` now admits callers it used to refuse | The tier ladder was inverted (`readonly < staff < auth`), so `"auth"` — documented as "any authenticated caller" — could be satisfied by no login token at all, and staff were *less* capable than non-staff on it. It is now `readonly < auth < staff` | Nothing, if `"auth"` meant what the docs say. If you were using `"auth"` as a *higher* tier than `"staff"`, change it to `"staff"`. Nothing in the shipped tree declares `"auth"`, so most projects are unaffected. |
| An endpoint that calls a disabled feature returns 503 instead of 500 | New `apps.smallstack.exceptions.FeatureDisabled`, translated by `api_view` for every endpoint. `ApprovalsDisabled` is one | Nothing — this is the fix. Subclass `FeatureDisabled` in your own feature's exception hierarchy to get the same treatment. |
| An `@api_view` endpoint that raised `PermissionDenied` now returns a JSON 403 instead of Django's HTML 403 | `api_view` translates it into the standard envelope, alongside the existing `Http404` branch | Nothing. |
| The Approvals card on `/smallstack/status/overview/` is **down** and it wasn't before | Core-service rows now need the monitor's live `inventory()` **and** its recorded state to be good. Previously a monitor recording FAIL still rendered a green "on", because the base `inventory()` returns `{"ok": True}` | Read the note now shown on the card — it names the action. Common causes: no worker on the `email` queue, the expiry sweep not running, or `SITE_DOMAIN` still at its `localhost:8000` default (see below). `scheduler-tick` had the identical bug and is fixed by the same change. |
| The Approvals monitor reports `approval emails link to localhost:8000` | Approvals mail is sent from a signal receiver or a task, so it has no request to derive a host from and builds its absolute console link from `SITE_DOMAIN` | **Set `SITE_DOMAIN`** to this install's real host — otherwise the console link in every approval email is dead, which breaks the "non-staff assignees decide via the emailed link" story. Or set `SMALLSTACK_APPROVALS_EMAILS_ENABLED=False` if you don't use the email channel. Skipped under `DEBUG`. |
| An approval email subject or bell title now reads `(assignee deactivated) …` | Every named assignee on that request is deactivated, so it fell back to broadcasting to all active staff. Previously silent | Re-assign the request. The fallback is deliberate (an approval must not go unseen) but it should not be invisible. |
| Decision emails reach more people than you expected, including the decider | Documented behaviour, previously documented **backwards** in both directions: the decision email goes to the requester **and the approvers, including the one who decided**. The in-app bell differs by exactly one person — it skips the actor | Nothing. `SMALLSTACK_APPROVALS_EMAILS_ENABLED=False` and per-kind `notify` are unchanged escape hatches. `apps/approvals/emails.py`'s module docstring is the authority. |
| A non-staff user sees an "Approvals" entry in the sidebar, or finds approvals in global search | The console has been LoginRequired + eligibility-scoped since the previous change, but had no nav entry outside the staff-only ADMIN section, and `search_access` still defaulted to STAFF | Nothing — rows are scoped by the same eligibility scoper every other read surface uses. Staff still see exactly one entry, in ADMIN. |
| Your own nav item needs a rule `auth_required`/`staff_required` can't express | New `nav.register(visible=<callable(request) -> bool>)`. A predicate that raises hides the item and logs; it never 500s the page | Optional. |
| A CRUD list's empty state says "There are no … yet. Create the first one." where it used to say "Nothing matches these filters" | The branch now keys off real search/filter params instead of `request.GET.urlencode`, which was truthy for pagination, ordering, the display toggle and the notification-bell marker | Nothing — this is the fix. If you overrode `object_list.html`, note the new `has_active_filters` context flag and the shared `crud/includes/empty_state.html`. |
| A custom template of yours shows raw `{# … #}` text | Django's `{# #}` is **single-line only**; a multi-line one is emitted verbatim as body text | Use `{% comment %}…{% endcomment %}`. `apps/smallstack/test_template_hygiene.py` now fails the build on any multi-line `{# … #}` anywhere in the tree, so your own templates are covered too. |

---

## v0.15.0 — CRUDViews require login by default (BREAKING)

**Who is affected:** any CRUDView that relied on the old empty-`mixins` default to be
**anonymous/public**. Views that set `mixins` explicitly — e.g. `[StaffRequiredMixin]`, which
every bundled framework view does — are unaffected.

**What changed:** `CRUDView.mixins` now defaults to `None` (secure), which the framework resolves
to `[LoginRequiredMixin]`. Previously the default was `[]` (no auth), so a CRUDView that *omitted*
`mixins` silently shipped anonymous HTML **and** REST endpoints. Now such a view requires login.

**Symptom on upgrade:** a page/endpoint that used to be public now redirects to the login page
(HTML) or returns `401` (REST) for anonymous visitors.

**Find affected views:**
```bash
# CRUDViews that set NO mixins (they inherit the new secure default):
grep -rLn "mixins =" $(grep -rln "CRUDView)" apps/)
```

**Migration — make public access explicit:**
```python
from apps.smallstack.crud import CRUDView, Action

# Opt into anonymous access with the readable flag (recommended):
class ProductCatalogView(CRUDView):
    model = Product
    public = True
    actions = [Action.LIST, Action.DETAIL]   # read-only — public writes are almost never intended

# …or the low-level equivalent:
class ProductCatalogView(CRUDView):
    mixins = []
```
Nothing to do if your CRUDViews already set `mixins` (login/staff) explicitly — an explicit list
always wins over the default and over `public`.

**New guard:** a CRUDView that is public (no auth mixins) **and** exposes write actions
(create/update/delete) with `enable_api=True` now emits a warning — restrict `actions` to
`LIST`/`DETAIL` for public views, or gate it. Note the REST API still requires authentication for
every request regardless (token or session), so a `public=True` view is public over HTML but its
API stays auth-gated.

## v0.14.0 — Django 6.1 + email `MAILERS` (breaking **only** if you set `EMAIL_BACKEND`)

**Who is affected:** downstream projects that define **`EMAIL_BACKEND`** (or any `EMAIL_HOST` /
`EMAIL_PORT` / `EMAIL_USE_TLS` / … *setting*) in their own `config/settings/*.py`. If you only set
these via **environment variables**, you're fine — nothing to do.

**Why:** SmallStack upgraded to **Django 6.1**, which consolidates email config into a single
[`MAILERS`](https://docs.djangoproject.com/en/6.1/topics/email/) dict (like `DATABASES`/`CACHES`) and
deprecates the flat `EMAIL_*` settings (removed in Django 7.0). The base settings now ship `MAILERS`.
Django 6.1 **raises `ImproperlyConfigured` if both `MAILERS` and a deprecated `EMAIL_*` setting are
defined** — so a downstream that still sets `EMAIL_BACKEND` in a settings module will fail to boot with:

> `Deprecated email settings are not allowed when MAILERS is defined: EMAIL_BACKEND.`

**Migration — replace the `EMAIL_*` settings with a `MAILERS` override:**

```python
# before (in your settings module)
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = "smtp.example.com"
EMAIL_USE_TLS = True

# after
MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "OPTIONS": {"host": "smtp.example.com", "use_tls": True},
    },
}
```

Or drop your override entirely and set the `EMAIL_*` **env vars** — SmallStack's
`config/settings/_email.py:build_mailers()` reads them into `MAILERS` for you (dev defaults to the
console backend, production to SMTP). `DEFAULT_FROM_EMAIL` / `SERVER_EMAIL` are unchanged (not
deprecated). `send_mail()`, `EmailMultiAlternatives`, and `mail_admins()` work exactly as before.

**Also removed upstream:** the deprecated `fail_silently=` argument on all framework mail calls (it's
removed in Django 7.0). If your own code passes `fail_silently=True`, wrap the send in `try/except`
instead; `fail_silently=False` is the default, so just drop it.

## v0.13.0 — Runbook app (additive, non-breaking)

**Who is affected:** everyone upgrading from v0.12.x. No manual steps are required — this entry is
informational.

**What's new:** the runbook dynamic-document system ships as a new `smallstack_runbook` app (documents
with immutable versioning, retention, subscriptions, and web / REST / MCP / CLI surfaces over one
service layer).

**Migrations:** `make migrate` applies ten new migrations automatically
(`smallstack_runbook.0001_initial` … `0010_runbook_is_public_runbook_owner`). This was verified with an
upgrade test — cloned v0.12.4, seeded data, merged v0.13.0, and migrated forward on the populated DB:
migrations applied cleanly, **no data loss**, `manage.py check` passed.

**New settings (all optional, safe defaults — no action needed):**

- `RUNBOOK_BASE_TEMPLATE`, `RUNBOOK_STAFF_REQUIRED` (default `True`), and the
  `RUNBOOK_GENERATED_*` retention caps — see `config/settings/smallstack.py`.
- `TRUST_PROXY_HEADERS` (default `False`) — only enable behind a trusted proxy that sets
  `X-Forwarded-For` (kamal-proxy does).

---

## v0.12.0 — `django-tables2` removed (BREAKING)

**Who is affected:** any downstream project that defined its own `tables.Table` subclass and
wired it to a CRUDView with `table_class = MyTable`, or imported from `apps.smallstack.tables`
(`ActionsColumn`, `BooleanColumn`, `DetailLinkColumn`).

**Symptom on merge/upgrade:** after `uv sync` drops `django_tables2`, the project fails to
import before any test runs:

```
ModuleNotFoundError: No module named 'django_tables2'
# and / or
ImportError: cannot import name 'ActionsColumn' from 'apps.smallstack.tables'
```

`apps/smallstack/tables.py` has been deleted; framework apps (usermanager, heartbeat,
explorer) moved to the `TableDisplay` / `{% crud_table %}` flow in the same release, so the
base stays green — the breakage only surfaces in *your* app's imports.

**Find affected sites:**

```bash
grep -rn "django_tables2\|apps.smallstack.tables\|table_class" apps/
```

**Migration:** replace the `Table` class with declarative attributes on the CRUDView.

```python
# BEFORE — apps/<app>/tables.py + views.py
class PortfolioTable(tables.Table):
    title = DetailLinkColumn(url_base="manage/portfolio", link_view="update")
    is_published = BooleanColumn()
    updated_at = tables.DateTimeColumn(format="M d, Y")
    actions = ActionsColumn(url_base="manage/portfolio")

class PortfolioCRUDView(CRUDView):
    table_class = PortfolioTable

# AFTER — views.py only (delete tables.py)
def _render_solution_type(value, obj):
    return format_html('<span class="badge">{}</span>', obj.get_solution_type_display())

class PortfolioCRUDView(CRUDView):
    list_fields = ["title", "solution_type", "is_published", "display_order", "updated_at"]
    link_field = "title"   # clickable -> detail (needs Action.DETAIL in actions)
    field_transforms = {"solution_type": _render_solution_type}
```

`TableDisplay` now handles automatically — no column class needed:

| Old column class | Now done by |
|---|---|
| choice display (`get_FOO_display()`) | automatic for choice fields |
| `BooleanColumn` | automatic ✓ / — for booleans |
| `DateTimeColumn(format=...)` | automatic localized datetime with tooltip |
| `ActionsColumn` | derived from the CRUDView's `actions` |
| `ActionsColumn` subclass (per-row filtering) | override `CRUDView.row_actions(cls, obj, request, default_actions)` |
| custom cell HTML | a `field_transforms` entry — a registered transform name, or a `(value, obj) -> str \| mark_safe` callable |

After migrating, remove `django-tables2` from your own `pyproject.toml` if you pinned it, and
delete the now-unused `apps/<app>/tables.py`.

### Also in v0.12.0 (additive): the status-monitoring subsystem

v0.12.0 also ships the pluggable status-monitoring system — `/smallstack/status/`, the
branded public `/status/` board, Site/External monitors, per-monitor SLA, and three
site-level **surface toggles** (`SMALLSTACK_PUBLIC_STATUS_ENABLED` /
`SMALLSTACK_API_ENABLED` / `SMALLSTACK_MCP_ENABLED`). It's **additive** — no breaking
change — but it touches shared config (`config/urls.py`, `config/settings/smallstack.py`)
and moves the CRUDView `views` autodiscover into `SmallStackConfig.ready()`. For the
merge integration points and the one gotcha (keep that autodiscover call or Search goes
empty), see **`docs/skills/merge-0.12.0.md`**.
