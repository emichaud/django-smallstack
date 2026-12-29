---
name: database
description: "Database overview — SQLite default + tuning (WAL/IMMEDIATE), backups, when to switch, SQLite→Postgres data migration"
license: MIT
metadata:
  source: "docs/skills/database.md"
  section: "Database & PostgreSQL"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/database.md` by `make skills-index` — edit the source, not this file.

# Skill: Database Configuration

SmallStack uses SQLite by default and supports PostgreSQL for production scaling. This skill covers database selection, configuration, backups, and migration between engines.

## Overview

SmallStack ships with SQLite as a deliberate choice — not a compromise. For solo developers, small teams, and internal tools, SQLite handles thousands of requests per second with zero configuration. When you need concurrent writes, advanced data types, or horizontal scaling, PostgreSQL is the upgrade path.

## File Locations

```
config/settings/
├── base.py                # Database configuration, SQLITE_OPTIONS
├── smallstack.py          # BACKUP_* settings
├── development.py         # SQLite default
└── production.py          # PostgreSQL option

db.sqlite3                     # SQLite database file (development)

backups/                   # Backup files (auto-managed)

apps/smallstack/docs/
├── database-sqlite.md     # In-app SQLite reference
├── database-postgresql.md # In-app PostgreSQL guide
└── database-backups.md    # In-app backup reference
```

## SQLite (Default)

### Database Location

In development, the database file lives at `db.sqlite3` in the project root. In production (Docker/Kamal), it uses a configurable path via `DATABASE_PATH` (default: `/app/data/db.sqlite3`) for volume mounting.

```python
# config/settings/base.py — shared SQLite tuning
from ._sqlite import SQLiteConnection  # elsewhere: from config.settings._sqlite import SQLiteConnection

SQLITE_OPTIONS = {
    "transaction_mode": "IMMEDIATE",
    "timeout": 5,
    "factory": SQLiteConnection,  # config/settings/_sqlite.py: retries the first switch to WAL
    "init_command": (
        "PRAGMA journal_mode=WAL;"
        "PRAGMA synchronous=NORMAL;"
        "PRAGMA temp_store=MEMORY;"
        "PRAGMA mmap_size=134217728;"
        "PRAGMA journal_size_limit=27103364;"
        "PRAGMA cache_size=2000;"
    ),
}

# config/settings/development.py
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": SQLITE_OPTIONS,
    }
}

# config/settings/production.py
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": config("DATABASE_PATH", default="/app/data/db.sqlite3"),
        "OPTIONS": SQLITE_OPTIONS,
    }
}
```

**Note:** Do not use `ATOMIC_REQUESTS = True` with `transaction_mode = "IMMEDIATE"` — every request would acquire an exclusive write lock upfront, serializing all traffic.

### When SQLite Works

| Use Case | Why |
|----------|-----|
| Internal tools | Single-user or small team, infrequent writes |
| Admin dashboards | Read-heavy workloads |
| Prototypes & MVPs | Ship fast, migrate later |
| Content sites | Blogs, docs, portfolios |
| Budget deployments | No database service fees |

## PostgreSQL

> **Dedicated Postgres skills** (read these for anything beyond the quick config
> below): [postgres/setup-local.md](postgres/setup-local.md) ·
> [postgres/production.md](postgres/production.md) ·
> [postgres/testing.md](postgres/testing.md) ·
> [postgres/sqlite-vs-postgres.md](postgres/sqlite-vs-postgres.md) (the
> behavioral differences — FTS tokenization, `varchar` enforcement, ordering).

### When to Switch

- "database is locked" errors persist even with WAL + IMMEDIATE tuning
- Need JSONB, arrays, full-text search
- Multiple developers need simultaneous write access
- Horizontal scaling (read replicas, connection pooling)

### Configuration

`DATABASE_URL` switches the database with no code edit. `development.py` reads
it already (unset = SQLite); `production.py` has the same two lines commented
out, to uncomment when production moves (see
[postgres/production.md](postgres/production.md)). Both parse it with
`config/settings/_database.py`'s `database_from_url`.

```bash
# .env
DATABASE_URL=postgres://postgres:password@localhost:5432/smallstack
```

### Install Driver

```bash
uv sync --all-extras          # the "postgres" extra (psycopg); or: uv add 'psycopg[binary]'
```

Quote `'psycopg[binary]'` if you `uv add` it: zsh (the macOS shell) reads the
unquoted brackets as a glob and stops with "no matches found".

## Migration: SQLite → PostgreSQL

```bash
# 1. Export from SQLite
uv run python manage.py dumpdata --natural-foreign --natural-primary -o data_dump.json

# 2. Switch DATABASE_URL to PostgreSQL

# 3. Apply migrations
make migrate

# 4. Import data
uv run python manage.py loaddata data_dump.json
```

## Backups (SQLite)

SmallStack ships a complete SQLite backup system: scheduled, manual, and downloadable.

### Quick Start

```bash
make backup                           # Create a backup
python manage.py backup_db --keep 5   # With custom retention
```

### Backup Settings

| Setting | Default | Description |
|---------|---------|-------------|
| `BACKUP_DIR` | `<project>/backups/` | Backup storage directory |
| `BACKUP_RETENTION` | `10` | Default number of backups to keep |
| `BACKUP_CRON_ENABLED` | `false` | Enable cron-based scheduled backups |
| `BACKUP_DOWNLOAD_ENABLED` | `true` | Allow downloads from web UI |

### Dashboard

Superusers access `/backups/` (every page under it, the downloads included, refuses other staff: a backup holds every password hash). Each backup file leaves out live sessions and unredeemed OAuth bearer keys, so restoring one signs everyone out. Pages:

- **Activity tab** — stat cards, backup history table with status badges
- **Files tab** — backup files on disk with sizes
- **Configuration tab** — current database and backup settings
- **Backup detail** — per-backup timeline, download, and metadata

### Scheduled Backups (Docker)

Enable with `BACKUP_CRON_ENABLED=true` in `docker-compose.yml` or `deploy.yml`. Default: daily at 2 AM UTC, retaining 14 days.

### Three-Layer Strategy

| Layer | Covers | Doesn't Cover |
|-------|--------|---------------|
| On-server backups | Bad deploys, data errors | VPS failure |
| Downloaded copies | VPS failure, provider outage | Freshness |
| VPS snapshots | Disk failure, server destruction | Provider outage |

## Production with Kamal

PostgreSQL as a Kamal accessory:

```yaml
accessories:
  db:
    image: postgres:16-alpine
    host: 107.170.48.56
    env:
      secret:
        - POSTGRES_PASSWORD
      clear:
        POSTGRES_DB: smallstack
        POSTGRES_USER: postgres
    directories:
      - data:/var/lib/postgresql/data
    ports:
      - "5432:5432"
```

## Best Practices

1. **Start with SQLite** — it handles more than you think
2. **Separate data from code** — use the `data/` directory pattern
3. **Enable backups early** — `BACKUP_CRON_ENABLED=true` in production
4. **Download copies periodically** — on-server backups don't survive VPS failure
5. **Migrate to PostgreSQL** only when you hit SQLite's limits (concurrent writes, advanced features)
6. **Use `DATABASE_URL`** for clean environment-based switching
