---
name: postgres-sqlite-vs-postgres
description: "Read before search/migration/SQL work — FTS self-provisioning, hyphen tokenization, varchar enforcement, query ordering, the \"green on SQLite, red on Postgres\" checklist"
license: MIT
metadata:
  source: "docs/skills/postgres/sqlite-vs-postgres.md"
  section: "Database & PostgreSQL"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/postgres/sqlite-vs-postgres.md` by `make skills-index` — edit the source, not this file.

# Skill: SQLite vs PostgreSQL — the differences that bite

SmallStack runs identically on SQLite and Postgres for *most* code. This skill
catalogues the places where they genuinely diverge — so you don't ship a change
that's green on SQLite and broken on Postgres (the default dev loop is SQLite,
so this is the common failure direction). Read it before touching **search,
data migrations, raw SQL, or order-sensitive queries**.

## Backend dispatch (how the DB choice propagates)

`apps/search/backends/__init__.py:get_backend()` picks the search backend from
`DATABASES['default']['ENGINE']`, cached for the process:

| ENGINE contains | Backend | Engine |
|---|---|---|
| `sqlite` | `SQLiteFTSBackend` | FTS5 virtual table, BM25 ranking |
| `postgresql` / `postgis` | `PostgresFTSBackend` | `tsvector` column + GIN, `ts_rank` |
| anything else | `FallbackBackend` | `__icontains` OR — slow, no ranking/operators |

`search_doctor` prints the active backend. `FallbackBackend` on Postgres means
psycopg isn't installed or `ENGINE` is wrong.

## Full-text search

### Self-provisioning (no migration, by design)

Both FTS backends **own their index structure** and create it at runtime in
`ensure_index()`, hooked to the `post_migrate` signal
(`apps/search/registry.py:ensure_all_indexes`). Neither requires a migration or
a field on the model:

- **SQLite** (`sqlite_fts.py`): `CREATE VIRTUAL TABLE IF NOT EXISTS
  <app>_<model>_search_idx USING fts5(...)` — a separate FTS5 table.
- **Postgres** (`postgres_fts.py`): `ALTER TABLE <table> ADD COLUMN IF NOT
  EXISTS search_vector tsvector` + `CREATE INDEX IF NOT EXISTS ... USING GIN
  (search_vector)` — a column on the model's own table.

Both write/read with **raw SQL** (field values resolved in Python, so `__`
paths work) and re-hydrate results via the ORM.

> **Why no `SearchVectorField` on the model + migration?** It would emit a
> `tsvector` column type that SQLite (the default) can't build, *and* make
> `makemigrations` perpetually want to create the runtime-managed column. Owning
> the index in the backend keeps the **same models working on both databases**
> with zero per-model migration work — for bundled (`User`, `APIToken`) and
> downstream models alike. This is the canonical "find option C" shape: the
> generic mechanism, not a per-model patch.

**Practical consequence:** after switching a project to Postgres, run
`migrate` (provisions columns) then `rebuild_search_index --all` (backfills
existing rows). New rows index automatically via post_save signals.

> **Existence-check DDL before issuing it — `IF NOT EXISTS` is not free.** A
> no-op `ALTER TABLE … ADD COLUMN IF NOT EXISTS` still takes an
> **AccessExclusiveLock** (verified on PG 16), briefly blocking every reader
> and writer on a live table; and Postgres refuses it outright when the
> transaction holds pending **deferred** constraint trigger events —
> `cannot ALTER TABLE "x" because it has pending trigger events`. Plain writes
> are not enough to trigger that: a non-deferrable FK's after-row trigger
> fires at end of statement, so the queue is empty by the next statement. It
> takes `SET CONSTRAINTS ALL DEFERRED` (what `loaddata` does) or a
> `DEFERRABLE INITIALLY DEFERRED` constraint. `ensure_index` therefore
> existence-checks both the column and the index and issues **no DDL at all**
> once provisioned, which is what makes `rebuild_search_index` safe to call
> from inside an open transaction.

### Tokenization differs — hyphens are the sharp edge

| Aspect | SQLite FTS5 | Postgres `smallstack_unaccent` |
|---|---|---|
| Hyphens | splits on `-` (separator) | stores the **compound** lexeme *plus* parts |
| Stemming | porter | english/porter |
| Accents | folded (`unicode61`): `cafe` finds `Café` | folded (`unaccent`): the same — **if** provisioned (below) |
| Prefix | `term*` | `term:*` (via `to_tsquery`) |
| Ranking | BM25 (negated; higher=better) | `ts_rank` (higher=better) |

**Accents.** Both engines ignore them: `cafe`, `Café` and `CAFÉ` find the same
rows. On Postgres that takes the `unaccent` extension; the search backend
provisions it with the columns (`CREATE EXTENSION IF NOT EXISTS unaccent`, then a
`smallstack_unaccent` text search configuration: `english` with `unaccent`
before the stemmer), and re-indexes the existing rows once when it first
creates it. `unaccent` is a *trusted* extension (Postgres 13+), so the role that
owns the database can install it; a managed Postgres without the contrib module,
or a role without `CREATE` on the database, can't. Then `migrate` logs a warning
("search stays accent-sensitive") and search runs on plain `english`: `café`
finds `Café`, `cafe` doesn't. To fix it, run `CREATE EXTENSION unaccent;` as a
superuser and `migrate` again. Check which one a database uses:

```sql
SELECT cfgname FROM pg_ts_config WHERE cfgname = 'smallstack_unaccent';  -- a row: accent-insensitive
```

(The built-in help search indexes the bundled docs with plain `english`: it
stays accent-sensitive on Postgres.)

The hyphen case is the one that actually breaks tests. For `alice-needle-zz`:

```
SQLite:    tokens → alice, needle, zz
Postgres:  to_tsvector('english','alice-needle-zz')
           → 'alic' 'alice-needle-zz' 'needl' 'zz'   (compound + parts)
```

So:
- A **single-word** query (`needle`, or the email part of `jean-paul`) matches
  on both — the part-lexemes are present on Postgres too.
- A **hyphenated query fragment** (`needle-zz`) matches on SQLite (splits) but
  **NOT** on Postgres: `plainto_tsquery('english','needle-zz')` →
  `'needle-zz' & 'needl' & 'zz'`, and the compound `needle-zz` isn't in the
  document (whose compound is the full `alice-needle-zz`).

**Rule:** search whole words. If a test needs a shared token across rows, use a
space (`"needle zz"`) not a hyphen — it matches via parts on both backends. See
the comment in `apps/search/tests/test_security.py`
(`test_visibility_filter_scopes_rows_per_user`).

### Dots and emails are worse than hyphens — one atomic token, NO parts

Hyphens at least leave part-lexemes on Postgres. Dotted tokens and emails do
not: the text-search parser classifies `unique.probe` / `alice@example.com` as
`file`/`email`-type tokens and stores them **whole, with no parts** — and
`plainto_tsquery` keeps the *query* atomic the same way. So document-side
splitting (the hyphen workaround) cannot rescue a dotted query:

```
SQLite:    'unique.probe'  → tokens: unique, probe        (dot is a separator)
Postgres:  to_tsvector('english','unique.probe')  → 'unique.probe'  (one token)
           plainto_tsquery('english','probe')     → no match
           plainto_tsquery('english','unique.probe') → matches only the
                                                       exact dotted token
```

Searching `probe` finds the row on SQLite and **misses it on Postgres**;
searching the email local-part (`alice`) behaves the same way. Tests (and UX
expectations) must query either the full dotted/email token or a word that
appears undotted in the document. There is no split-the-document fix here —
the asymmetry is on the query side too.

Absolute rank *values* also differ (BM25 vs ts_rank) — never assert on a
specific score, only on ordering/membership.

## Data migrations & `CharField` length

**Postgres enforces `varchar(N)`; SQLite ignores it.** Postgres validates the
length of a `SET`/`INSERT` literal against the column type **even when zero rows
match**. A `RunPython` data migration that assigns an over-length temporary
value passes on SQLite and **fails every fresh Postgres `make setup`**:

```python
# field is CharField(max_length=10)
.update(triggered_by="_scheduler2")   # 11 chars → DataError on Postgres, fine on SQLite
```

This is exactly how migration `0005` shipped broken for 12 releases (SQLite-only
dev loop). **Rule:** keep every value a migration writes within the column's
`max_length`, temp values included; run migrations against Postgres before
tagging.

## The recurring bug: `except Exception` around a DB statement

Hit **four times** in one week (search signals, telemetry writes, help-index
probes, `ensure_index`), so it gets its own section. On Postgres a failed
statement **poisons the whole transaction** — every later statement returns
`current transaction is aborted, commands ignored until end of transaction
block` — while SQLite treats it as one failed statement and carries on. So:

```python
try:                                        # ❌ the except is a LIE on Postgres
    with connection.cursor() as cur:        #    the caller's transaction is now
        cur.execute("SELECT 1 FROM maybe_missing_table")   #    dead, and this hid it
except Exception:
    return 0

try:                                        # ✓ savepoint — failure is contained
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SELECT 1 FROM maybe_missing_table")
except Exception:
    return 0
```

Two consequences worth internalising:

- **The visible error is usually not the culprit.** It is whatever ran *next* —
  Django's `INSERT INTO django_migrations`, the activity middleware's log
  write, an unrelated view's query. When you see `InFailedSqlTransaction`,
  the bug is upstream of it; read the **Postgres server log**
  (`docker logs <pg>`), which records the first real `ERROR:` *with the
  statement that caused it*. That is the fastest way to the culprit.
- **"Probe by failing" is not free.** Asking the database a question by
  running a query and catching the error (does this table exist? does this
  column exist?) costs the whole transaction on Postgres. Ask a question that
  *succeeds* instead — `information_schema` / `pg_class` — or savepoint the
  probe.

**Rule:** every `except` around a DB statement needs a savepoint, or it is a
promise that only holds on SQLite.

## Sequences are NOT transactional — never assert a specific pk

`nextval()` is exempt from rollback on Postgres (by design: concurrent
inserters must not block on each other), so a test's rolled-back rows still
consume ids. SQLite's `rowid` counter rolls back with the transaction, so the
first row in every test is `pk=1` there — and a hard-coded pk passes forever in
the default dev loop:

```python
MonitoredSurface.objects.create(...)
assert reverse("…-delete", kwargs={"pk": 1}) in body   # passes ALONE on both;
                                                        # fails on Postgres as
                                                        # soon as an earlier test
                                                        # created one of these
```

The symptom is order-dependent and maddening: green in isolation, red in a full
run, moving as tests are added. **Rule:** assert on `obj.pk` from the row you
created, never a literal. (A literal pk is fine when the row must *not* exist —
`pk=99999` "not found" tests — or when the URL shape is all that matters, e.g.
an `OPTIONS` metadata probe.)

Same family: anything that assumes a *count* of pre-existing rows, or that
`AutoField` values are contiguous.

## Query ordering

Postgres returns rows in **no guaranteed order** without `ORDER BY`; SQLite
often returns insertion order, which masks missing `order_by()`. A test that
asserts `qs[0]` or a sequence without ordering can pass on SQLite and flake on
Postgres (watch for `UnorderedObjectListWarning`). **Rule:** add explicit
`order_by()` anywhere order is asserted or paginated.

## Other divergences

| Area | SQLite | Postgres | Mitigation |
|---|---|---|---|
| String `=` / `LIKE` | case-insensitive for ASCII | **case-sensitive** | use `iexact`/`icontains` when you mean case-insensitive |
| `GROUP BY` / `DISTINCT ON` | lenient | strict (every selected col must be grouped) | follow standard SQL; `distinct('field')` is Postgres-only |
| Booleans / JSON / arrays | emulated | native types | prefer Django field types over raw SQL |
| Concurrent writes | single writer (WAL helps) | true MVCC | Postgres if you need it |
| `make backup` / `backup_db` | ✅ supported | ❌ **SQLite-only** (copies the `.sqlite3` file) | use `pg_dump` / managed backups |

## How to test the search divergence

```bash
# Spin up Postgres (see setup-local.md / testing.md), then:
TEST_DB=postgres TEST_DB_PORT=5433 uv run pytest apps/search -q --no-cov

# Inspect tokenization directly to debug a non-match:
docker exec ss-pg psql -U postgres -d smallstack -At -c \
  "select to_tsvector('english','alice-needle-zz'), plainto_tsquery('english','needle-zz');"

# End-to-end sanity in the shell (expect > 0 hits, no FieldError in stderr):
uv run python manage.py shell -c "
from django.contrib.auth import get_user_model
from apps.search.registry import search_all
u = get_user_model().objects.get(username='admin')
print(len(search_all('admin', user=u)))"
```

A query that returns hits on SQLite but `[]` on Postgres, with no stderr error,
is almost always the **hyphen/tokenization** case above — not a backend bug.

## The "green on SQLite, red on Postgres" checklist

Before tagging a release or merging search/migration/SQL work:

- [ ] Ran the suite with `TEST_DB=postgres` (0 failures)
- [ ] Ran a **from-scratch `migrate` against an EMPTY Postgres** (~1 min) — the
      cheapest gate for the whole transaction-poisoning class: a failed
      statement poisons the entire Postgres transaction ("current transaction
      is aborted"), so the *visible* error is often Django's next statement,
      not the culprit; SQLite carries on and hides the category. Fresh-DB runs
      also order `post_migrate` provisioning AFTER every migration, which
      incremental databases never exercise
- [ ] Any data migration's written values fit the column `max_length`
- [ ] Every `except` around a DB statement wraps it in `transaction.atomic()`
      (a savepoint) — otherwise the "contained failure" is SQLite-only
- [ ] No migration **creates or saves rows of a searchable model** — the
      search index is provisioned at `post_migrate`, and any `except
      Exception` around a DB write is a backend-dependent promise unless the
      write is wrapped in `transaction.atomic()` (a savepoint)
- [ ] No test asserts a literal primary key (sequences don't roll back on
      Postgres — use `obj.pk`)
- [ ] Order-sensitive queries/tests have explicit `order_by()`
- [ ] FTS tests search whole words, not hyphenated fragments
- [ ] Case-sensitivity intent is explicit (`iexact`/`icontains`)
- [ ] Backups on Postgres use `pg_dump`, not `make backup`

## Related

- [setup-local.md](setup-local.md) · [production.md](production.md) · [testing.md](testing.md)
- [../search.md](../search.md) — the search opt-in guide (FTS5/PG-FTS, MCP tool)
- [../database.md](../database.md) — database overview, SQLite tuning, backups
