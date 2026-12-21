"""``screenshot_auth`` mints a shot-scraper session, for the dev superuser or,
with ``--user``, for an account of your own (main-review T4-8): the light-mode
recipe sets the signed-in account's theme, and on a shared server the
superuser's theme is everyone's."""

from __future__ import annotations

import io
import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db


def _session_user_id(**options) -> str:
    out = io.StringIO()
    call_command("screenshot_auth", stdout=out, stderr=io.StringIO(), **options)
    cookie = json.loads(out.getvalue())["cookies"][0]
    return SessionStore(session_key=cookie["value"]).load()["_auth_user_id"]


def test_the_default_is_the_dev_superuser(monkeypatch) -> None:
    monkeypatch.setenv("DEV_SUPERUSER_USERNAME", "c3_dev_admin")
    user_id = _session_user_id()
    admin = get_user_model().objects.get(username="c3_dev_admin")
    assert admin.is_superuser and user_id == str(admin.pk)


def test_user_signs_in_as_that_account_and_changes_no_other() -> None:
    shots = get_user_model().objects.create_user("c3_shots", password="x")
    shots.profile.theme_preference = "light"
    shots.profile.save()

    assert _session_user_id(user="c3_shots") == str(shots.pk)
    assert not get_user_model().objects.filter(is_superuser=True).exists()


def test_user_never_creates_an_account() -> None:
    with pytest.raises(CommandError, match="c3_nobody"):
        call_command("screenshot_auth", user="c3_nobody", stdout=io.StringIO())
    assert not get_user_model().objects.filter(username="c3_nobody").exists()
