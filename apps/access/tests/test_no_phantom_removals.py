"""Removing what isn't there records nothing (evaluation 56, T3-2).

Django's ``post_remove`` ``pk_set`` is the set asked to be removed, not the set
removed, so ``user.groups.remove(group_they_are_not_in)`` used to record a
"Removed from group" event for a membership that never existed.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission

from apps.access.models import AccessEvent

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    alice = User.objects.create_user(username="c2_alice", password="p")
    bob = User.objects.create_user(username="c2_bob", password="p")
    held = Group.objects.create(name="C2 held")
    other = Group.objects.create(name="C2 other")
    p1, p2 = Permission.objects.order_by("pk")[:2]
    alice.groups.add(held)
    alice.user_permissions.add(p1)
    held.permissions.add(p1)
    return alice, bob, held, other, p1, p2


def _count(kind):
    return AccessEvent.objects.filter(kind=kind).count()


def test_user_groups_remove_records_only_real_memberships(world):
    alice, bob, held, other, *_ = world
    before = _count("group_removed")
    alice.groups.remove(other)  # never a member
    assert _count("group_removed") == before
    alice.groups.remove(held, other)
    events = AccessEvent.objects.filter(kind="group_removed").order_by("pk")[before:]
    assert [(e.subject_id, e.group_id) for e in events] == [(alice.pk, held.pk)]


def test_group_user_set_remove_records_only_real_members(world):
    alice, bob, held, *_ = world
    before = _count("group_removed")
    held.user_set.remove(bob)  # bob isn't in it
    assert _count("group_removed") == before
    held.user_set.remove(alice, bob)
    events = AccessEvent.objects.filter(kind="group_removed").order_by("pk")[before:]
    assert [e.subject_id for e in events] == [alice.pk]


def test_user_permissions_remove_records_only_held_permissions(world):
    alice, bob, _held, _other, p1, p2 = world
    before = _count("permission_removed")
    alice.user_permissions.remove(p2)
    p2.user_set.remove(alice)
    assert _count("permission_removed") == before
    alice.user_permissions.remove(p1, p2)
    assert _count("permission_removed") == before + 1


def test_group_permissions_remove_records_only_granted_permissions(world):
    _alice, _bob, held, _other, p1, p2 = world
    before = _count("group_permission_removed")
    held.permissions.remove(p2)
    p2.group_set.remove(held)
    assert _count("group_permission_removed") == before
    p1.group_set.remove(held)
    assert _count("group_permission_removed") == before + 1


def test_clear_still_records_each_removal(world):
    alice, *_ = world
    before = _count("group_removed")
    alice.groups.clear()
    assert _count("group_removed") == before + 1
