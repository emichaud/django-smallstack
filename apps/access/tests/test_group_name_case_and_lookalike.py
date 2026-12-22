"""Gate G1-1 and G1-3 (minors-notes C4): a group name is taken when either its
case-folded form or its look-alike reading matches an existing group's, and a
declaration adopts the best match only.

- G1-1: the look-alike table read capitals first, so Cyrillic and Greek names
  differing only by case (``ТОР`` / ``тор``, ``ΝΑ`` / ``να``) no longer
  collided, though they had as a case match before C2-7.
- G1-3: a declaration that several existing groups matched took the first in
  table order (a Cyrillic look-alike before its own Latin case variant), and
  that group's members got the declared permissions."""

from __future__ import annotations

import json
import logging

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.access import registry, services
from apps.access.registry import register_group, sync_groups
from apps.access.system_checks import check_declared_group_matches
from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db


@pytest.fixture
def root(db):
    return get_user_model().objects.create_superuser("c4-root", "c4@example.com", "pw-123456")


def _table_letters() -> list[str]:
    return [chr(code) for code in services._CONFUSABLE_LATIN]


def test_every_table_letter_keys_the_same_in_either_case():
    for letter in _table_letters():
        assert services.group_name_key(letter.upper()) == services.group_name_key(letter.lower()), letter
        assert services.group_name_keys(letter.upper()) == services.group_name_keys(letter.lower()), letter


@pytest.mark.parametrize(
    ("first", "second"),
    [("g1 ТОР", "g1 тор"), ("g1 ΝΑ", "g1 να"), ("g1 МИР", "g1 мир"), ("g1 КОТ", "g1 Кот"), ("ՏՕՏ", "տօտ")],
)
def test_case_variants_in_another_alphabet_are_one_name(root, first, second):
    services.create_group(first, actor=root, source="cli")
    with pytest.raises(services.GroupRefused, match="ignoring case"):
        services.create_group(second, actor=root, source="cli")
    assert not Group.objects.filter(name=second).exists()


def test_rest_refuses_a_cyrillic_case_variant(root):
    agent = Agent(root, access_level="auth")
    assert agent.rest("POST", "/smallstack/api/access/groups/", {"name": "g1 ТОР"}).status_code == 201
    resp = agent.rest("POST", "/smallstack/api/access/groups/", {"name": "g1 тор"})
    assert resp.status_code == 400 and "ignoring case" in json.dumps(resp.json(), ensure_ascii=False)
    assert list(Group.objects.filter(name__startswith="g1 ").values_list("name", flat=True)) == ["g1 ТОР"]


def test_a_small_letter_lookalike_of_a_latin_capital_name_is_taken(root):
    # тор is ТОР in capitals, which reads as TOP.
    services.create_group("TOP", actor=root, source="cli")
    with pytest.raises(services.GroupRefused, match="looks like"):
        services.create_group("тор", actor=root, source="cli")


def test_different_names_still_coexist(root):
    for name in ["мир", "Москва", "μService", "Ωmega", "δέλτα", "cop", "cep", "вот", "бот", "na"]:
        services.create_group(name, actor=root, source="cli")
    assert Group.objects.filter(name__in=["вот", "бот", "na"]).count() == 3


def test_a_declaration_adopts_its_case_variant_over_a_lookalike(monkeypatch, root):
    monkeypatch.setattr(registry, "_groups", {})
    plain = get_user_model().objects.create_user("c4-plain", "p@example.com", "pw-123456")
    cyrillic = Group.objects.create(name="G1ТОР")  # older, so first in table order
    cyrillic.user_set.add(plain)
    latin = Group.objects.create(name="G1TOP")
    register_group("G1Top", permissions=["accounts.view_user"])
    summary = sync_groups(source="test")
    latin.refresh_from_db()
    cyrillic.refresh_from_db()
    assert latin.name == "G1Top" and latin.permissions.filter(codename="view_user").exists()
    assert cyrillic.name == "G1ТОР" and not cyrillic.permissions.exists()
    assert not get_user_model().objects.get(pk=plain.pk).has_perm("accounts.view_user")
    assert summary["ambiguous"] == {}


def test_a_declared_cyrillic_name_adopts_its_lower_case_group(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    existing = Group.objects.create(name="мир")
    register_group("МИР", permissions=["accounts.view_user"])
    sync_groups(source="test")
    existing.refresh_from_db()
    assert existing.name == "МИР" and not Group.objects.filter(name="мир").exists()


def test_several_equal_matches_adopt_none_and_are_reported(monkeypatch, caplog):
    monkeypatch.setattr(registry, "_groups", {})
    first = Group.objects.create(name="c4 ops")
    second = Group.objects.create(name="C4 OPS")  # made before case matching, say
    register_group("C4 Ops", permissions=["accounts.view_user"])
    with caplog.at_level(logging.WARNING, logger="apps.access.registry"):
        summary = sync_groups(source="test")
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.name, second.name) == ("c4 ops", "C4 OPS")
    assert not first.permissions.exists() and not second.permissions.exists()
    assert not Group.objects.filter(name="C4 Ops").exists()
    assert summary["ambiguous"] == {"C4 Ops": ["c4 ops", "C4 OPS"]}
    assert "none was adopted" in caplog.text
    warnings = check_declared_group_matches()
    assert [w.id for w in warnings] == ["access.W003"] and "'c4 ops', 'C4 OPS'" in warnings[0].msg
    # Renaming one away settles it: the next sync adopts the other.
    second.name = "c4 ops old"
    second.save()
    assert check_declared_group_matches() == []
    sync_groups(source="test")
    first.refresh_from_db()
    assert first.name == "C4 Ops" and first.permissions.filter(codename="view_user").exists()
