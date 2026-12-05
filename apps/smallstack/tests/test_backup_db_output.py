"""``backup_db --output`` never deletes or scrubs a file it shouldn't, and two
backups in one second get two files (Test Lab evaluation 48, G4-1 / G4-2)."""

from __future__ import annotations

import sqlite3
from unittest import mock

import pytest
from django.core.management import call_command
from django.db import connection

from apps.smallstack.views import new_backup_path

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(connection.vendor != "sqlite", reason="backups are SQLite-only"),
]


def _site_db(tmp_path):
    """A database whose scrub fails (none of the scrubbed tables exist)."""
    path = tmp_path / "site.sqlite3"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE app_thing (id integer PRIMARY KEY)")
    con.commit()
    con.close()
    return path


def test_output_that_is_the_database_itself_is_refused(tmp_path, settings, capsys):
    site = _site_db(tmp_path)
    before = site.read_bytes()
    with mock.patch.dict(settings.DATABASES["default"], {"NAME": str(site)}):
        call_command("backup_db", output=str(site))
    assert site.exists() and site.read_bytes() == before
    assert "the database itself" in capsys.readouterr().err


def test_a_file_the_run_never_wrote_survives_a_failure(tmp_path, settings):
    site = _site_db(tmp_path)
    keep = tmp_path / "notes.txt"
    keep.write_text("not a backup")
    real_connect = sqlite3.connect

    def failing(path, *a, **kw):
        if str(path) == str(site):
            raise sqlite3.OperationalError("disk I/O error")
        return real_connect(path, *a, **kw)

    with (
        mock.patch.dict(settings.DATABASES["default"], {"NAME": str(site)}),
        mock.patch("apps.smallstack.management.commands.backup_db.sqlite3.connect", failing),
    ):
        call_command("backup_db", output=str(keep))
    assert keep.read_text() == "not a backup"


def test_a_file_overwritten_with_an_unscrubbed_copy_is_removed(tmp_path, settings):
    site = _site_db(tmp_path)
    out = tmp_path / "latest.sqlite3"
    sqlite3.connect(out).close()  # yesterday's backup, overwritten in place
    with mock.patch.dict(settings.DATABASES["default"], {"NAME": str(site)}):
        call_command("backup_db", output=str(out))
    assert not out.exists()  # the database went in, the scrub failed: it may hold keys


def test_two_backups_in_one_second_get_two_files(tmp_path):
    first, second = new_backup_path(tmp_path), new_backup_path(tmp_path)
    assert first != second
    assert first.exists() and second.exists()
    assert second.name.startswith(first.name.removesuffix(".sqlite3")) and second.name.endswith("-2.sqlite3")
