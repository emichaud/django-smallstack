"""Every surface that creates an account answers a case-insensitively taken
email with a validation error, never a 500 or a crash (Test Lab evaluation 48,
G2-5). The database refuses it (``accounts_user_email_ci_unique``); each
surface must ask first."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()

PW = "N3w-Str0ng-pass!"


@pytest.fixture
def taken():
    return User.objects.create_user("g25-owner", password=PW, email="G25.Owner@Example.com")


@pytest.fixture
def auth_header():
    admin = User.objects.create_user("g25-admin", password=PW, is_staff=True)
    admin.user_permissions.add(*Permission.objects.filter(codename__in=["add_user", "change_user"]))
    _, raw = APIToken.create_token(admin, name="auth", token_type="manual", access_level="auth")
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


@override_settings(SMALLSTACK_API_REGISTER_ENABLED=True)
@pytest.mark.parametrize("email", ["g25.owner@example.com", "G25.OWNER@EXAMPLE.COM", " g25.Owner@example.com "])
def test_register_refuses_a_taken_email_with_a_400(client, taken, auth_header, email):
    response = client.post(
        "/api/auth/register/",
        data=json.dumps({"username": "g25-new", "password": PW, "email": email}),
        content_type="application/json",
        **auth_header,
    )
    assert response.status_code == 400
    assert response.json()["errors"]["email"] == ["A user with that email address already exists."]
    assert not User.objects.filter(username="g25-new").exists()


@override_settings(SMALLSTACK_API_REGISTER_ENABLED=True)
def test_register_without_an_email_still_works_twice(client, auth_header):
    for name in ("g25-a", "g25-b"):
        response = client.post(
            "/api/auth/register/",
            data=json.dumps({"username": name, "password": PW}),
            content_type="application/json",
            **auth_header,
        )
        assert response.status_code == 201, response.content
    assert list(User.objects.filter(username__in=["g25-a", "g25-b"]).values_list("email", flat=True)) == [None, None]


def test_ensure_superuser_with_a_taken_email_creates_it_without_one(taken, monkeypatch):
    monkeypatch.setenv("DJANGO_SUPERUSER_USERNAME", "g25-root")
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", PW)
    monkeypatch.setenv("DJANGO_SUPERUSER_EMAIL", "g25.OWNER@example.com")
    out = StringIO()
    call_command("ensure_superuser", stdout=out)  # the container entrypoint: must not crash
    root = User.objects.get(username="g25-root")
    assert root.is_superuser and root.email is None
    assert "already" in out.getvalue()


def test_sc_new_user_refuses_a_taken_email(taken):
    User.objects.create_superuser("g25-sc-root", password=PW)
    with pytest.raises(CommandError, match="already exists"):
        call_command(
            "sc", "new", "accounts.user", "--username=g25-sc", "--email=G25.owner@EXAMPLE.com",
            "--user", "g25-sc-root", stdout=StringIO(),
        )
    assert not User.objects.filter(username="g25-sc").exists()


def test_the_invite_form_refuses_a_taken_email(taken):
    from apps.accounts.forms import InviteUserForm

    form = InviteUserForm(data={"email": "g25.owner@EXAMPLE.com"})
    assert not form.is_valid() and "email" in form.errors


def test_the_signup_form_takes_no_email(client):
    from apps.accounts.forms import SignupForm

    assert "email" not in SignupForm().fields
