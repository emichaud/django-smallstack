"""Gate G1-4 (minors-notes C4): the request log showed any staff account the
access API's membership paths (``PUT …/users/<user>/groups/<group>/``), which
say who was added to which group: the fact the Access pages and the log's
access events show only to holders of ``accounts.view_user``. The access app
registers those route parameters for redaction (``redact_route_params``), so
the request is recorded as ``…/users/***/groups/***/``, on every surface that
reads the request log; the access events keep who and what."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client

from apps.smallstack.tests.agent_client import Agent

from ..models import RequestLog

pytestmark = pytest.mark.django_db

User = get_user_model()
ROUTE = "/smallstack/api/access/users/<str:user>/groups/<str:group>/"


@pytest.fixture
def membership_put(db):
    root = User.objects.create_superuser("c4-root", "c4@example.com", "pw-123456")
    target = User.objects.create_user("c4_target", "t@example.com", "pw-123456")
    Group.objects.create(name="c4-secret-team")
    resp = Agent(root, access_level="auth").rest("PUT", "/smallstack/api/access/users/c4_target/groups/c4-secret-team/")
    assert resp.status_code == 200, resp.content
    assert target.groups.filter(name="c4-secret-team").exists()
    return target


def test_the_recorded_path_names_neither_the_user_nor_the_group(membership_put):
    row = RequestLog.objects.get(route=ROUTE, method="PUT")
    assert row.path == "/smallstack/api/access/users/***/groups/***/"
    assert not RequestLog.objects.filter(path__contains="c4-secret-team").exists()
    assert not RequestLog.objects.filter(path__contains="c4_target").exists()


def test_a_staff_account_reads_no_membership_off_the_request_log(membership_put):
    snoop = User.objects.create_user("c4_snoop", "s@example.com", "pw-123456", is_staff=True)
    client = Client(SERVER_NAME="localhost")
    client.force_login(snoop)
    html = client.get("/smallstack/activity/requests/?q=groups").content.decode()
    assert "/users/***/groups/***/" in html
    assert "c4-secret-team" not in html and "c4_target" not in html


def test_the_upgrade_migration_redacts_old_rows(db):
    old = "/smallstack/api/access/users/bob/groups/c4-old-team/"
    RequestLog.objects.create(path=old, route=ROUTE, method="PUT", status_code=200, response_time_ms=1)
    RequestLog.objects.create(
        path="/smallstack/api/access/groups/",
        route="/smallstack/api/access/groups/",
        method="GET",
        status_code=200,
        response_time_ms=1,
    )
    module = importlib.import_module("apps.activity.migrations.0007_redact_route_params")
    module.redact_paths(django_apps, None)
    paths = set(RequestLog.objects.values_list("path", flat=True))
    assert paths == {"/smallstack/api/access/users/***/groups/***/", "/smallstack/api/access/groups/"}


def test_other_routes_with_a_user_parameter_are_untouched():
    from apps.smallstack.redaction import redact_path

    assert redact_path("/smallstack/activity/users/7/", "/smallstack/activity/users/<int:pk>/") == (
        "/smallstack/activity/users/7/"
    )
    assert redact_path("/x/profile/bob/", "/x/profile/<str:user>/") == "/x/profile/bob/"
