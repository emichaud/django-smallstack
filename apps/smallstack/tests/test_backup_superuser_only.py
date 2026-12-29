"""Backups are superuser-only, and a backup file carries no live sessions
(Test Lab evaluation 48, T1-8 / G1-1).

A copy of the SQLite database holds every password hash and, before this fix,
every live session key: a staff account with no permissions could download it
and replay a superuser's session cookie.
"""

from __future__ import annotations

import sqlite3
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory
from django.urls import reverse

from apps.mcp.models import OAuthAuthorizationCode
from apps.smallstack.models import BackupRecord

pytestmark = pytest.mark.django_db

User = get_user_model()

SESSION_KEY = "s3cr3tsessionkey0123456789abcdef"
OAUTH_TABLE = OAuthAuthorizationCode._meta.db_table


@pytest.fixture
def staff(client):
    # Staff holding every permission still isn't a superuser.
    from django.contrib.auth.models import Permission

    user = User.objects.create_user("bk-staff", password="x", is_staff=True)
    user.user_permissions.set(Permission.objects.all())
    return user


@pytest.fixture
def root():
    return User.objects.create_superuser("bk-root", password="x")


@pytest.fixture
def live_db(tmp_path, settings):
    """A file database with a live session in it, standing in for the site's."""
    path = tmp_path / "site.sqlite3"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE django_session (session_key varchar(40) PRIMARY KEY, session_data text, expire_date datetime)"
    )
    con.execute("INSERT INTO django_session VALUES (?, 'data', '2999-01-01')", (SESSION_KEY,))
    con.execute("CREATE TABLE app_thing (id integer PRIMARY KEY, name text)")
    con.execute("INSERT INTO app_thing VALUES (1, 'kept')")
    # Every scrub target must be present (a missing one refuses the backup).
    con.execute(f'CREATE TABLE "{OAUTH_TABLE}" (id integer PRIMARY KEY, raw_key varchar(128))')
    con.commit()
    con.close()
    settings.BACKUP_DIR = str(tmp_path / "backups")
    fake = {"engine": "sqlite3", "is_sqlite": True, "db_path": str(path), "db_size": 1}
    with (
        # ENGINE too: on a Postgres test run the site's engine is postgresql,
        # and backup_db decides by ENGINE (evaluation 56, Postgres pass).
        mock.patch.dict(settings.DATABASES["default"], {"NAME": str(path), "ENGINE": "django.db.backends.sqlite3"}),
        mock.patch("apps.smallstack.views._get_db_info", return_value=fake),
    ):
        yield path


SURFACES = [
    ("get", "smallstack:backups", {}),
    ("get", "smallstack:backup_detail", {"pk": 1}),
    ("get", "smallstack:backup_stat_detail", {"stat": "success"}),
    ("post", "smallstack:backup_now", {}),
    ("post", "smallstack:backup_download", {}),
    ("get", "smallstack:backup_file_download", {"filename": "db-x.sqlite3"}),
]


@pytest.mark.parametrize("method, name, kwargs", SURFACES, ids=[s[1] for s in SURFACES])
def test_staff_are_refused_every_backup_surface(client, staff, live_db, method, name, kwargs):
    BackupRecord.objects.create(pk=1, filename="db-x.sqlite3", file_size=1, duration_ms=1, status="success")
    client.force_login(staff)

    response = getattr(client, method)(reverse(f"smallstack:{name.split(':')[1]}", kwargs=kwargs))

    assert response.status_code == 403
    assert not list((live_db.parent / "backups").glob("*.sqlite3"))  # nothing was written


def test_a_superuser_still_downloads_a_backup(client, root, live_db):
    client.force_login(root)

    response = client.post(reverse("smallstack:backup_download"))

    assert response.status_code == 200
    assert response["Content-Type"] == "application/x-sqlite3"


def _rows(path, table):
    con = sqlite3.connect(path)
    try:
        return con.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
    finally:
        con.close()


def test_a_downloaded_backup_holds_no_sessions(client, root, live_db):
    client.force_login(root)

    response = client.post(reverse("smallstack:backup_download"))
    body = b"".join(response.streaming_content)

    # Not in the table, and not left behind on a free page either.
    assert SESSION_KEY.encode() not in body
    files = list((live_db.parent / "backups").glob("db-*.sqlite3"))
    assert len(files) == 1
    assert _rows(files[0], "django_session") == []
    assert _rows(files[0], "app_thing") == [(1, "kept")]


def test_the_backup_command_leaves_no_sessions_either(live_db, settings):
    call_command("backup_db")

    (path,) = (live_db.parent / "backups").glob("db-*.sqlite3")
    assert _rows(path, "django_session") == []
    assert SESSION_KEY.encode() not in path.read_bytes()


def test_unredeemed_oauth_keys_are_scrubbed(tmp_path):
    from apps.smallstack.views import scrub_backup

    path = tmp_path / "b.sqlite3"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE django_session (session_key varchar(40) PRIMARY KEY)")
    con.execute(f'CREATE TABLE "{OAUTH_TABLE}" (id integer PRIMARY KEY, raw_key varchar(128))')
    con.execute(f"INSERT INTO \"{OAUTH_TABLE}\" VALUES (1, 'rawbearerkeyXYZ')")
    con.commit()
    con.close()

    scrub_backup(path)

    assert _rows(path, f'"{OAUTH_TABLE}"') == [(1, "")]
    assert b"rawbearerkeyXYZ" not in path.read_bytes()


def test_the_nav_item_and_widget_are_for_superusers(staff, root):
    from apps.smallstack.dashboard_widgets import BackupsDashboardWidget
    from apps.smallstack.navigation import nav

    def labels(user):
        request = RequestFactory().get("/smallstack/")
        request.user = user
        return [i["label"] for s in nav.get_nav_items(request) for i in s["items"]]

    assert "Backups" not in labels(staff)
    assert "Backups" in labels(root)
    assert not BackupsDashboardWidget().visible_to(staff)
    assert BackupsDashboardWidget().visible_to(root)
