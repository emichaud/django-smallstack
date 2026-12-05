"""Eval 48 G2-3: ``access.E001`` also reports a role set on the Access page
(a database row) that a later code declaration claims, and the check survives
a database that isn't migrated yet (checks run before ``migrate``)."""

from __future__ import annotations

import logging

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import OperationalError

from apps.access import directory, registry, services, system_checks
from apps.access.registry import register_group

User = get_user_model()


@pytest.fixture
def clean(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})


@pytest.mark.django_db
def test_e001_reports_a_page_role_a_code_alias_claims(clean):
    root = User.objects.create_superuser("g23_root", password="p")
    page_group = Group.objects.create(name="g23 page group")
    services.set_directory_role(page_group, "G23.Later", actor=root, source="test")
    assert system_checks.check_directory_role_collisions() == []

    register_group("g23 code group", permissions=[], directory_role="G23.Code", accepts=["G23.Later"])

    errors = system_checks.check_directory_role_collisions()
    assert [e.id for e in errors] == ["access.E001"]
    assert "'G23.Later'" in errors[0].msg
    assert "g23 page group" in errors[0].msg and "g23 code group" in errors[0].msg
    assert "Access page" in errors[0].msg


def test_e001_skips_the_page_roles_when_the_database_isnt_ready(clean, monkeypatch, caplog):
    def no_table():
        raise OperationalError("no such table: access_managedgroup")

    monkeypatch.setattr(directory, "page_role_claims", no_table)
    register_group("g23 a", permissions=[], directory_role="G23.A")
    with caplog.at_level(logging.DEBUG, logger="apps.access.system_checks"):
        assert system_checks.check_directory_role_collisions() == []
    assert "page" in caplog.text.lower()
