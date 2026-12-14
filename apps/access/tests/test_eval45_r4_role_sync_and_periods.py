"""Test Lab evaluation 45, rounds 4-6: the group sync after migrate when a
declared directory role is already carried, and review/evidence periods out of
range, ported from fix/access-eval45-r4 (T6-3, G7-1, G7-3, G11-7, T7-8).

A role set on the Access pages that a declaration claims stays a clash for a
person to settle (access.E001 stops migrate first, eval 48 G2-3); the sync no
longer crashes on it when run anyway. A role left on a group no longer declared
(a declaration renamed, keeping its role) is released to the declaration.
"""

from __future__ import annotations

import json
import logging
from datetime import date

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command
from django.test import Client

from apps.access import registry, reviews, services, system_checks
from apps.access.models import AccessEvent, ManagedGroup
from apps.access.registry import register_group, sync_groups
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
BASE = "/smallstack/api/access/"


@pytest.fixture
def root(db):
    return User.objects.create_superuser("root", "root@example.com", "p")


@pytest.fixture
def declarations(monkeypatch):
    """Declarations made here don't outlive the test."""
    monkeypatch.setattr(registry, "_groups", dict(registry._groups))


# --- T6-3: a declaration claiming a role set on the Access pages ----------------------------


def test_t6_3_a_page_role_a_declaration_claims_is_a_clash_not_a_crash(declarations, root, caplog):
    writers = Group.objects.create(name="Writers")
    member = User.objects.create_user("m", password="p")
    member.groups.add(writers)
    services.set_directory_role(writers, "Blog.Editors", actor=root, source="web:/x/")
    register_group(
        "Declared editors", permissions=["accounts.view_user"], app_label="tests", directory_role="Blog.Editors"
    )
    # migrate stops here first: the clash is for a person to settle.
    assert any(e.id == "access.E001" for e in system_checks.check_directory_role_collisions())
    # Run anyway (--skip-checks, a direct call): no IntegrityError, nothing taken from the page group.
    with caplog.at_level(logging.WARNING, logger="apps.access.registry"):
        summary = sync_groups()
    assert summary["role_clashes"] == {"Declared editors": "Writers"}
    assert summary["released_roles"] == {}
    declared = ManagedGroup.objects.get(group__name="Declared editors")
    assert declared.source == "code" and declared.directory_role is None
    assert ManagedGroup.objects.get(group=writers).directory_role == "Blog.Editors"
    assert member.groups.filter(pk=writers.pk).exists()
    assert "access.E001" in caplog.text
    # Settled by making the page group local: the next sync gives the declaration its role.
    services.set_directory_role(writers, "", actor=root, source="web:/x/")
    summary = sync_groups()
    assert summary["role_clashes"] == {}
    assert ManagedGroup.objects.get(group__name="Declared editors").directory_role == "Blog.Editors"


# --- G7-1 / G7-3 / G11-7: a declaration renamed, keeping its role ---------------------------


def test_g7_1_a_declaration_renamed_keeping_its_role_syncs(declarations):
    register_group("Old editors", permissions=["accounts.view_user"], app_label="tests", directory_role="Blog.Editors")
    sync_groups()
    # The next release renames the declaration and keeps the role.
    del registry._groups["Old editors"]
    register_group("New editors", permissions=["accounts.view_user"], app_label="tests", directory_role="Blog.Editors")
    summary = sync_groups()
    assert ManagedGroup.objects.get(group__name="New editors").directory_role == "Blog.Editors"
    old = ManagedGroup.objects.get(group__name="Old editors")  # kept, shown as no longer declared
    assert old.directory_role is None and old.source == "code"
    assert summary["released_roles"] == {"Old editors": "Blog.Editors"}
    assert summary["role_clashes"] == {}


def test_g7_3_g11_7_a_released_role_is_recorded_as_the_group_held_it(declarations):
    register_group("Old editors", permissions=[], app_label="tests", directory_role="Blog.Editors", staff=True)
    sync_groups()
    del registry._groups["Old editors"]
    register_group("New editors", permissions=[], app_label="tests", directory_role="blog.editors")
    sync_groups()
    old = Group.objects.get(name="Old editors")
    event = AccessEvent.objects.filter(kind="directory_role_set", group=old).latest("pk")
    assert event.detail["from"] == "Blog.Editors"  # its own casing (G11-7)
    assert event.detail["staff"] is True  # the staff flag it had (G7-3)
    assert event.detail["to"] == "" and event.detail["declared_by"] == "New editors"


# --- T7-8: a period out of range is refused, not a 500 -------------------------------------


def test_t7_8_a_period_out_of_range_is_refused_not_a_500(client, root):
    client.force_login(root)
    q = "?from=9999-12-30&to=9999-12-31"
    page = client.get("/smallstack/access/evidence/" + q, follow=True)
    assert page.status_code == 200 and any("between" in str(m) for m in page.context["messages"])
    assert client.get("/smallstack/access/evidence/changes.csv" + q).status_code == 400
    assert client.get("/smallstack/access/evidence.zip" + q).status_code == 400
    _token, raw = APIToken.create_token(user=root, name="t", access_level="auth")
    rest = Client(enforce_csrf_checks=True).get(BASE + "evidence/" + q, HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert rest.status_code == 400 and "between" in json.loads(rest.content)["errors"]["__all__"][0]
    with pytest.raises(CommandError, match="between"):
        call_command("access", "evidence", "--from", "9999-12-30", "--to", "9999-12-31")
    with pytest.raises(reviews.ReviewRefused, match="between"):
        reviews.open_review(period_start=date(1800, 1, 1), period_end=date(1800, 3, 31), scope="privileged", actor=root)


def test_t7_8_the_period_rule():
    assert reviews.period_problem(date(2026, 1, 1), date(2026, 3, 31)) == ""
    assert "ends before" in reviews.period_problem(date(2026, 3, 31), date(2026, 1, 1))
    assert "between" in reviews.period_problem(date(1899, 12, 31), date(1900, 1, 31))
    assert "between" in reviews.period_problem(date(9998, 12, 1), date(9999, 1, 1))
