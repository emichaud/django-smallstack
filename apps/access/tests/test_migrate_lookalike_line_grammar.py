"""Gate G4-7 (minors-notes C8): ``migrate``'s look-alike line used the
plural verb for one group ("but 'Аpprover' only look like it"), where the
logged warning and ``access.W004`` say "looks". It now agrees with the count,
as they do."""

from __future__ import annotations

import pytest
from django.apps import apps as global_apps
from django.contrib.auth.models import Group

from apps.access import registry
from apps.access.apps import _sync_groups_after_migrate
from apps.access.registry import register_group

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})


def _migrate_line(capsys) -> str:
    _sync_groups_after_migrate(global_apps.get_app_config("access"), verbosity=1)
    return next(line for line in capsys.readouterr().out.splitlines() if "access.W004" in line)


def test_one_lookalike_group_looks_like_it(capsys):
    Group.objects.create(name="c8 тор4")
    register_group("C8 TOP4", permissions=[])
    line = _migrate_line(capsys)
    assert "existing group 'c8 тор4' only looks like it" in line, line


def test_two_lookalike_groups_look_like_it(capsys):
    Group.objects.create(name="c8 Аb")
    Group.objects.create(name="c8 аB")
    register_group("c8 AB", permissions=[])
    line = _migrate_line(capsys)
    assert "existing groups 'c8 Аb', 'c8 аB' only look like it" in line or (
        "existing groups 'c8 аB', 'c8 Аb' only look like it" in line
    ), line
