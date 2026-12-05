"""Eval 48, coder A: linking by email is off by default and, when a project
turns it on, only ever picks a pre-provisioned account (L-1, G1-1, T2-4); the
Easy Auth reader never links by email (G1-2); sign_in_or_refuse normalises
provider and subject (T2-3)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.access import directory, registry
from apps.access.models import AccessEvent, DirectoryIdentity
from apps.access.registry import register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def declared(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})
    register_group("e48 staffers", permissions=[], app_label="tests", directory_role="E48.Staff", staff=True)
    register_group("e48 ops", permissions=[], app_label="tests", directory_role="E48.Ops")
    sync_groups(source="test")


@pytest.fixture
def link_on(settings):
    settings.SMALLSTACK_DIRECTORY_LINK_BY_EMAIL = True


def _linked() -> int:
    return AccessEvent.objects.filter(kind=AccessEvent.Kind.IDENTITY_LINKED).count()


def test_default_does_not_hand_a_self_set_email_to_the_victims_subject(declared):
    """L-1 / G1-1 repro: mallory types the victim's address on her profile;
    the victim's first sign-in must not land in mallory's account."""
    mallory = User.objects.create_user("e48_mallory", email="victim@corp.test", password="hers")
    identity = directory.sign_in_or_refuse("entra", "oid-victim", ["E48.Staff", "E48.Ops"], email="victim@corp.test")
    assert identity is not None and identity.user != mallory
    mallory.refresh_from_db()
    assert not mallory.is_staff and not mallory.groups.exists() and not mallory.directory_identities.exists()
    assert _linked() == 0


@pytest.mark.parametrize(
    "kwargs, why",
    [
        ({"password": "hers"}, "account with a password"),
        ({"is_staff": True}, "staff account"),
        ({"is_active": False}, "deactivated account"),
    ],
)
def test_link_on_refuses_anything_but_a_pre_provisioned_account(declared, link_on, caplog, kwargs, why):
    """With the setting on: never an account with a usable password (L-1),
    never staff, never deactivated (T2-4)."""
    target = User.objects.create_user("e48_target", email="t@corp.test", **kwargs)
    identity = directory.sign_in("entra", "oid-t", ["E48.Ops"], email="T@corp.test")[0]
    assert identity.user != target
    target.refresh_from_db()
    assert not target.groups.exists() and not target.directory_identities.exists()
    assert _linked() == 0
    assert f"did not link {why} e48_target by email" in caplog.text


def test_link_on_refuses_an_account_another_directory_identity_holds(declared, link_on):
    """An account a directory sign-in created (or linked) is that subject's,
    never a target for another provider's email."""
    first = directory.sign_in("okta", "sub-1", ["E48.Ops"], email="shared@corp.test")[0]
    second = directory.sign_in("entra", "oid-2", ["E48.Ops"], email="shared@corp.test")[0]
    assert second.user != first.user and _linked() == 0


def test_link_on_links_a_pre_provisioned_account_and_records_the_email(declared, link_on):
    invited = User.objects.create_user("e48_invited", email="Invited@Corp.test")  # no password: invited
    identity = directory.sign_in_or_refuse("entra", "oid-inv", ["E48.Ops"], email="invited@corp.test")
    assert identity is not None and identity.user == invited
    event = AccessEvent.objects.get(kind=AccessEvent.Kind.IDENTITY_LINKED, subject=invited)
    assert event.detail == {"provider": "entra", "subject": "oid-inv", "how": "email", "email": "Invited@corp.test"}


def test_link_by_email_false_never_links_even_when_on(declared, link_on):
    """G1-2: a caller whose email claim isn't verified (Easy Auth) passes
    link_by_email=False; the subject gets an account of its own."""
    invited = User.objects.create_user("e48_inv2", email="inv2@corp.test")
    identity = directory.sign_in_or_refuse(
        "entra", "oid-inv2", ["E48.Ops"], email="inv2@corp.test", link_by_email=False
    )
    assert identity is not None and identity.user != invited and _linked() == 0


def test_sign_in_or_refuse_normalises_provider_and_subject(declared):
    """T2-3: 'Entra' and ' oid ' find the identity 'entra'/'oid' made, so a
    known subject is synced (stripped) before it is refused."""
    identity, _ = directory.sign_in("entra", "oid-n", ["E48.Ops"])
    assert identity.user.groups.filter(name="e48 ops").exists()
    assert directory.sign_in_or_refuse("Entra", " oid-n ", []) is None
    assert not identity.user.groups.filter(name="e48 ops").exists()
    assert DirectoryIdentity.objects.filter(subject__icontains="oid-n").count() == 1
    assert Group.objects.filter(name="e48 ops").exists()
