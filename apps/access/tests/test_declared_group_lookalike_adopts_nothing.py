"""Gate G3-1 (minors-notes C6): a declaration adopts an existing group only
when its name matches exactly or ignoring case and spacing (the same letters).

A group whose name only looks like the declared one (Cyrillic ``тор2`` read in
capitals is ``TOP2``; Turkish ``fıles`` is ``FILES``; Cyrillic ``ТОР`` as
written) was renamed to the declared spelling and its members got the declared
permissions: a grant to whoever is in a group someone else named. It now adopts
nothing and creates nothing (the declared name would collide with it); the
sync logs it and lists it under ``lookalike``, ``migrate`` prints it, and
``manage.py check`` warns ``access.W004`` until a person renames one."""

from __future__ import annotations

import logging

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.access import registry
from apps.access.registry import register_group, sync_groups
from apps.access.system_checks import check_declared_group_matches

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})


@pytest.mark.parametrize(
    ("existing", "declared"),
    [("c6 тор2", "C6 TOP2"), ("c6 fıles", "c6 files"), ("C6 ТОР", "C6 TOP")],
)
def test_a_lookalike_only_match_adopts_and_creates_nothing(existing, declared, caplog):
    member = get_user_model().objects.create_user("c6-member", "m@example.com", "pw-123456")
    group = Group.objects.create(name=existing)
    group.user_set.add(member)
    register_group(declared, permissions=["accounts.view_user"])
    with caplog.at_level(logging.WARNING, logger="apps.access.registry"):
        summary = sync_groups(source="test")
    group.refresh_from_db()
    assert group.name == existing and not group.permissions.exists()
    assert not Group.objects.filter(name=declared).exists()
    assert not get_user_model().objects.get(pk=member.pk).has_perm("accounts.view_user")
    assert summary["lookalike"] == {declared: [existing]}
    assert summary["ambiguous"] == {} and declared not in summary["created"] + summary["adopted"]
    assert "only looks like" in caplog.text and "access.W004" in caplog.text
    warnings = check_declared_group_matches()
    assert [w.id for w in warnings] == ["access.W004"]
    assert repr(existing) in warnings[0].msg and "rename" in warnings[0].hint.lower()
    # Renaming the look-alike away settles it: the next sync creates the declared group.
    group.name = "c6 something else"
    group.save()
    assert check_declared_group_matches() == []
    sync_groups(source="test")
    assert Group.objects.get(name=declared).permissions.filter(codename="view_user").exists()
    assert not get_user_model().objects.get(pk=member.pk).has_perm("accounts.view_user")


def test_migrate_prints_a_lookalike_only_match(capsys):
    from django.apps import apps as global_apps

    from apps.access.apps import _sync_groups_after_migrate

    Group.objects.create(name="c6 тор3")
    register_group("C6 TOP3", permissions=[])
    _sync_groups_after_migrate(global_apps.get_app_config("access"), verbosity=1)
    out = capsys.readouterr().out
    assert "'C6 TOP3'" in out and "'c6 тор3'" in out and "access.W004" in out


def test_a_case_variant_is_still_adopted(caplog):
    group = Group.objects.create(name="c6 ops")
    register_group("C6 Ops", permissions=["accounts.view_user"])
    summary = sync_groups(source="test")
    group.refresh_from_db()
    assert group.name == "C6 Ops" and group.permissions.filter(codename="view_user").exists()
    assert summary["lookalike"] == {} and check_declared_group_matches() == []


def test_a_case_variant_wins_over_a_lookalike():
    lookalike = Group.objects.create(name="C6ТОР")  # older
    latin = Group.objects.create(name="c6top")
    register_group("C6Top", permissions=["accounts.view_user"])
    summary = sync_groups(source="test")
    latin.refresh_from_db()
    lookalike.refresh_from_db()
    assert latin.name == "C6Top" and lookalike.name == "C6ТОР" and not lookalike.permissions.exists()
    assert summary["lookalike"] == {}
