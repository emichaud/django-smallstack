"""A backup of the real schema carries no live credential (Test Lab evaluation
48, G2-1).

The scrub used to name its tables with literals, and one was wrong
(``mcp_oauthauthorizationcode``; the app label is ``mcp_server``), so the
statement was skipped and an unredeemed OAuth code's raw bearer key stayed in
every backup. These tests back up the migrated test database itself, then read
the file back, so a renamed table or app label fails here instead of slipping
through.
"""

from __future__ import annotations

import sqlite3
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import connection

from apps.mcp.models import OAuthAuthorizationCode
from apps.smallstack.models import APIToken, BackupRecord

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(connection.vendor != "sqlite", reason="backups are SQLite-only"),
]

User = get_user_model()


@pytest.fixture
def site_db(tmp_path, settings):
    """Write the test database (schema and rows) to a file and point the
    backup at it, as if it were the site's database."""

    def snapshot():
        path = tmp_path / "site.sqlite3"
        connection.ensure_connection()
        # iterdump, not .backup(): the test's open transaction holds the rows,
        # and a backup from a connection mid-write never finishes.
        dest = sqlite3.connect(path, isolation_level=None)
        for statement in connection.connection.iterdump():
            try:
                dest.execute(statement)
            except sqlite3.OperationalError:
                pass  # full-text search shadow tables; not what this test reads
        dest.close()
        return path

    settings.BACKUP_DIR = str(tmp_path / "backups")
    return snapshot


def _rows(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_a_backup_holds_no_live_key_from_any_scrubbed_table(site_db, settings):
    from apps.smallstack.views import _do_backup

    user = User.objects.create_user("g21-user", password="x")
    token, raw_key = APIToken.create_token(user=user, name="g21 oauth")
    OAuthAuthorizationCode.objects.create(
        code="g21code", user=user, api_token=token, raw_key=raw_key,
        redirect_uri="https://client.example/cb", code_challenge="c",
    )
    session = SessionStore()
    session["g21"] = "signed in"
    session.create()
    session_key = session.session_key

    path = site_db()
    # The source really holds both secrets, so the test can fail.
    source = path.read_bytes()
    assert raw_key.encode() in source and session_key.encode() in source

    with mock.patch.dict(settings.DATABASES["default"], {"NAME": str(path)}):
        record = _do_backup(triggered_by="test")

    assert record.status == "success", record.error_message
    backup = (path.parent / "backups" / record.filename)
    body = backup.read_bytes()
    assert raw_key.encode() not in body
    assert session_key.encode() not in body
    code_table = OAuthAuthorizationCode._meta.db_table
    assert _rows(backup, f'SELECT code, raw_key FROM "{code_table}"') == [("g21code", "")]  # noqa: S608
    assert _rows(backup, f'SELECT COUNT(*) FROM "{Session._meta.db_table}"') == [(0,)]  # noqa: S608
    # The token itself is kept (hashed): a restore still knows it exists.
    assert _rows(backup, f'SELECT hashed_key FROM "{APIToken._meta.db_table}" WHERE id = {token.pk}') == [  # noqa: S608
        (token.hashed_key,)
    ]


def test_a_scrub_target_missing_from_the_file_fails_loudly(tmp_path):
    from apps.smallstack.views import BackupScrubError, scrub_backup

    path = tmp_path / "b.sqlite3"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE app_thing (id integer PRIMARY KEY)")
    con.commit()
    con.close()

    with pytest.raises(BackupScrubError, match=OAuthAuthorizationCode._meta.db_table):
        scrub_backup(path)


def test_a_backup_whose_scrub_fails_is_not_left_on_disk(tmp_path, settings):
    from apps.smallstack.views import _do_backup

    path = tmp_path / "site.sqlite3"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE app_thing (id integer PRIMARY KEY)")
    con.commit()
    con.close()
    settings.BACKUP_DIR = str(tmp_path / "backups")

    with mock.patch.dict(settings.DATABASES["default"], {"NAME": str(path)}):
        record = _do_backup(triggered_by="test")

    assert record.status == "failed"
    assert "scrub" in record.error_message
    assert not list((tmp_path / "backups").glob("*.sqlite3"))
    assert BackupRecord.objects.filter(status="success").count() == 0
