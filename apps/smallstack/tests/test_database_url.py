"""``DATABASE_URL`` switches the development database with no code edit; unset,
SQLite stays the default (evaluation 56, P1-12).

The in-file recipe in ``development.py`` disagreed with the Postgres skill and
failed as written; it now points at the skill and reads one env var.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from config.settings._database import database_from_url

ROOT = Path(__file__).resolve().parents[3]


def _dev_databases(**env: str) -> dict:
    environ = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    environ.update({"DJANGO_SETTINGS_MODULE": "config.settings.development", "SECRET_KEY": "p112-test", **env})
    code = (
        "import json; from django.conf import settings; "  # settings only: no driver needed
        "print(json.dumps(settings.DATABASES['default'], default=str))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=environ, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_unset_is_sqlite():
    assert _dev_databases()["ENGINE"] == "django.db.backends.sqlite3"
    assert _dev_databases(DATABASE_URL="")["ENGINE"] == "django.db.backends.sqlite3"


def test_a_postgres_url_switches_development_to_postgres():
    db = _dev_databases(DATABASE_URL="postgres://postgres:s%40cret@localhost:5433/smallstack")
    assert db["ENGINE"] == "django.db.backends.postgresql"
    assert (db["NAME"], db["USER"], db["PASSWORD"], db["HOST"], db["PORT"]) == (
        "smallstack",
        "postgres",
        "s@cret",
        "localhost",
        "5433",
    )


def test_database_from_url():
    pg = database_from_url("postgresql://u:p@db.example:5432/app?sslmode=require", CONN_MAX_AGE=60)
    assert pg["OPTIONS"] == {"sslmode": "require"} and pg["CONN_MAX_AGE"] == 60 and pg["PORT"] == "5432"
    assert database_from_url("postgres://u@localhost/app")["PORT"] == ""
    assert database_from_url("sqlite:///db.sqlite3")["NAME"] == "db.sqlite3"
    assert database_from_url("sqlite:////tmp/x.db")["NAME"] == "/tmp/x.db"
    with pytest.raises(ValueError, match="names no database"):
        database_from_url("postgres://u:p@localhost:5432/")
    with pytest.raises(ValueError, match="isn't supported"):
        database_from_url("mysql://u:p@localhost/app")


def test_the_in_file_recipe_matches_the_skill():
    source = (ROOT / "config" / "settings" / "development.py").read_text()
    skill = (ROOT / "docs" / "skills" / "postgres" / "setup-local.md").read_text()
    assert "docs/skills/postgres/setup-local.md" in source
    assert "POSTGRES_DB=smallstack" in source and "POSTGRES_DB=smallstack" in skill
    assert "uv add psycopg[binary]" not in source  # unquoted, zsh reads [] as a glob
    assert "DATABASE_URL=postgres://postgres:postgres@localhost:5432/smallstack" in skill
