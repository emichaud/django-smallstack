"""``DATABASE_URL`` → a ``DATABASES["default"]`` entry.

``development.py`` reads ``DATABASE_URL`` (environment or ``.env``) so switching
a local project to Postgres needs no code edit; unset, SQLite stays the default.
The recipe is ``docs/skills/postgres/setup-local.md``.

Two schemes: ``postgres://`` / ``postgresql://`` (user, password, host, port,
database name, and ``?sslmode=…``-style options), and ``sqlite:///relative.db``
or ``sqlite:////absolute/path.db``. Anything else is refused at startup rather
than read as something it isn't.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

_POSTGRES = {"postgres", "postgresql", "pgsql"}


def database_from_url(url: str, **extra: Any) -> dict[str, Any]:
    """The Django database settings *url* names, plus *extra* keys."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme in _POSTGRES:
        name = unquote(parts.path.lstrip("/"))
        if not name:
            raise ValueError(f"DATABASE_URL names no database: {url!r} (postgres://user:pass@host:5432/<name>)")
        db: dict[str, Any] = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": name,
            "USER": unquote(parts.username or ""),
            "PASSWORD": unquote(parts.password or ""),
            "HOST": parts.hostname or "",
            "PORT": str(parts.port or ""),
        }
        options = dict(parse_qsl(parts.query))
        if options:
            db["OPTIONS"] = options
    elif scheme == "sqlite":
        # sqlite:///db.sqlite3 → "db.sqlite3"; sqlite:////abs/db.sqlite3 → "/abs/db.sqlite3"
        path = unquote(parts.path)[1:] if parts.path.startswith("/") else unquote(parts.path)
        db = {"ENGINE": "django.db.backends.sqlite3", "NAME": path or ":memory:"}
    else:
        raise ValueError(f"DATABASE_URL scheme {parts.scheme!r} isn't supported (postgres:// or sqlite:///)")
    db.update(extra)
    return db
