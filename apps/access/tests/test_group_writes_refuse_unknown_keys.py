"""T1-4 (minors-notes C2-4): REST group create and PATCH refuse a key they don't
take, naming the ones they do, as the MCP tools refuse an unknown argument.
``{"name": ..., "permissions": [...]}`` answered 201 with a group that granted
nothing, and an agent read the 201 as "granted"."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db

BASE = "/smallstack/api/access/groups/"


@pytest.fixture
def agent(db):
    admin = get_user_model().objects.create_superuser("c24-admin", "c24@example.com", "pw-123456")
    return Agent(admin, access_level="auth")


def test_create_with_an_unknown_key_is_refused_and_makes_nothing(agent):
    resp = agent.rest("POST", BASE, {"name": "c24-new", "permissions": ["accounts.delete_user"]})
    assert resp.status_code == 400, resp.content
    error = resp.json()["error"] if "error" in resp.json() else resp.json()
    text = str(error)
    assert "permissions" in text and "name" in text
    assert not Group.objects.filter(name="c24-new").exists()


def test_create_with_only_name_still_works(agent):
    resp = agent.rest("POST", BASE, {"name": "c24-ok"})
    assert resp.status_code == 201, resp.content
    assert Group.objects.filter(name="c24-ok").exists()


def test_patch_with_an_unknown_key_is_refused_and_changes_nothing(agent):
    Group.objects.create(name="c24-grp")
    resp = agent.rest("PATCH", f"{BASE}c24-grp/", {"name": "c24-renamed", "permissions": ["accounts.view_user"]})
    assert resp.status_code == 400, resp.content
    text = str(resp.json())
    assert "permissions" in text and "directory_role" in text
    assert Group.objects.filter(name="c24-grp").exists() and not Group.objects.filter(name="c24-renamed").exists()


def test_patch_with_known_keys_still_works(agent):
    Group.objects.create(name="c24-grp2")
    resp = agent.rest("PATCH", f"{BASE}c24-grp2/", {"name": "c24-grp2b"})
    assert resp.status_code == 200, resp.content
    assert Group.objects.filter(name="c24-grp2b").exists()
