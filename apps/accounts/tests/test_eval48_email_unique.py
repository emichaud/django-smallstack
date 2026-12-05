"""Eval 48, coder A (S1-7): user emails are unique whatever their case, in
the database and in every account form; no email stays allowed many times."""

from __future__ import annotations

import importlib

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction

from apps.usermanager.forms import UserAccountForm, UserCreateForm

pytestmark = pytest.mark.django_db

User = get_user_model()


def test_the_database_refuses_a_case_variant_duplicate():
    User.objects.create_user("e48_a", email="Same@x.test")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create(username="e48_b", email="same@X.test")


def test_many_accounts_may_have_no_email():
    for n in range(3):
        User.objects.create_user(f"e48_none{n}")
    User.objects.create(username="e48_none_explicit", email=None)
    assert User.objects.filter(email__isnull=True, username__startswith="e48_none").count() == 4


def test_the_user_manager_forms_refuse_a_case_variant(db):
    root = User.objects.create_superuser("e48_root", password="p")
    User.objects.create_user("e48_owner", email="owner@x.test")
    create = UserCreateForm(
        data={
            "username": "e48_new",
            "email": "OWNER@x.test",
            "password1": "S3cure-pass-e48",
            "password2": "S3cure-pass-e48",
        },
        user=root,
    )
    assert not create.is_valid() and "email" in create.errors
    other = User.objects.create_user("e48_other", email="other@x.test")
    edit = UserAccountForm(
        data={"username": "e48_other", "email": "Owner@X.test", "is_active": "on"}, instance=other, user=root
    )
    assert not edit.is_valid() and "email" in edit.errors
    keep = UserAccountForm(
        data={"username": "e48_other", "email": "OTHER@x.test", "is_active": "on"}, instance=other, user=root
    )
    assert keep.is_valid(), keep.errors


def _run_precheck():
    migration = importlib.import_module("apps.accounts.migrations.0004_email_case_insensitive_unique")

    class Apps:
        @staticmethod
        def get_model(app_label, name):
            return User

    class Editor:
        connection = connection

    migration.refuse_case_variant_duplicates(Apps, Editor)


def test_the_migration_precheck_passes_clean_data():
    User.objects.create_user("e48_m1", email="m1@x.test")
    User.objects.create_user("e48_m2")
    _run_precheck()


def test_the_migration_stops_on_case_variant_duplicates_with_the_list():
    """Data from before the constraint (the profile form allowed it): the
    migration names the accounts and changes nothing. Simulated by dropping the
    index inside the test's transaction (DDL rolls back on SQLite and Postgres)."""
    with connection.cursor() as cursor:
        cursor.execute("DROP INDEX accounts_user_email_ci_unique")
    User.objects.create_user("e48_carol", email="carol@x.test")
    User.objects.create_user("e48_mallory", email="CAROL@x.test")
    with pytest.raises(RuntimeError) as exc:
        _run_precheck()
    message = str(exc.value)
    assert "e48_carol <carol@x.test>" in message and "e48_mallory <CAROL@x.test>" in message
    assert "run migrate again" in message


def test_the_migration_refusal_is_a_command_error_without_a_traceback():
    """G3-4: ``migrate`` prints a CommandError as one message (no 40-line
    traceback), and the wording says what it didn't change: other apps'
    migrations in the same run may already have applied."""
    from django.core.management import CommandError

    with connection.cursor() as cursor:
        cursor.execute("DROP INDEX accounts_user_email_ci_unique")
    User.objects.create_user("e48_dan", email="dan@x.test")
    User.objects.create_user("e48_dana", email="DAN@x.test")
    with pytest.raises(CommandError) as exc:
        _run_precheck()
    assert isinstance(exc.value, RuntimeError)  # callers that caught RuntimeError still do
    assert "No account was changed" in str(exc.value)
