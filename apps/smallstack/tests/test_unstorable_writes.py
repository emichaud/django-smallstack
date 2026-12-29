"""Writes that skip a form are held to what the database can store (evaluation 56, P1-4, P1-5, P1-11, P1-16).

A form refuses a value longer than its column and a NUL; service functions,
runbook writes, MCP tools, tag lists and a few form fields without a
``max_length`` didn't. On Postgres the INSERT raised ``DataError`` (500 /
``-32603``); on SQLite the value was stored. Now every save of a framework model
is checked (``apps.smallstack.storable``) and a refusal is a 400 naming the
field, on both engines; display names are stored without control or bidi
characters.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError

from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db


@pytest.fixture
def root():
    return get_user_model().objects.create_superuser("store-root", "store@example.com", "pw")


@pytest.fixture
def agent(root):
    return Agent(root)


def _refused(resp, field: str | None = None) -> dict:
    assert resp.status_code == 400, (resp.status_code, resp.content[:300])
    error = resp.json()["error"]
    assert error["code"] in ("invalid_argument", "validation_error")
    assert "varying" not in error["message"] and "DataError" not in error["message"]
    if field:
        assert field in str(error), error
    return error


# ---- the class: every write path, one rule --------------------------------


def test_a_service_write_of_an_over_long_or_nul_value_is_refused_on_every_engine():
    from apps.runbook.models import Runbook

    with pytest.raises(ValidationError) as caught:
        Runbook.objects.create(slug="s" * 500, name="x")
    assert "slug" in caught.value.message_dict
    groups = Group.objects.count()
    with pytest.raises(ValidationError) as caught:
        Group.objects.create(name="a\x00b")
    assert "name" in caught.value.message_dict
    assert not Runbook.objects.exists() and Group.objects.count() == groups


def test_a_json_field_holding_a_nul_is_refused():
    from apps.webhooks.models import WebhookEndpoint

    with pytest.raises(ValidationError) as caught:
        WebhookEndpoint.objects.create(name="h", target_url="https://example.com/h", headers={"k": "v\x00"})
    assert "headers" in caught.value.message_dict


def test_a_display_name_is_stored_without_control_or_bidi_characters(root, agent):
    from apps.dashboards.models import Dashboard

    resp = Agent(root, access_level="auth").rest(
        "POST", "/smallstack/api/access/groups/", {"name": "p1\x01\x08\x1b\x7fctrl"}
    )
    assert resp.status_code in (200, 201), resp.content
    assert Group.objects.filter(name="p1ctrl").exists()

    board = Dashboard.objects.create(slug="store-board", name="Board")
    resp = agent.rest("PATCH", f"/smallstack/api/dashboards/boards/{board.pk}/", {"name": "p1‮gnp.exe"})
    assert resp.status_code == 200, resp.content
    board.refresh_from_db()
    assert board.name == "p1gnp.exe"
    # a joiner an emoji or a script needs is kept
    board.name = "team \U0001f469‍\U0001f4bb"
    board.save()
    board.refresh_from_db()
    assert board.name == "team \U0001f469‍\U0001f4bb"


# ---- the repros, over REST ------------------------------------------------------


def test_rest_runbook_create_refuses_an_over_long_slug_or_name(agent):
    from apps.runbook.models import Runbook

    _refused(agent.rest("POST", "/smallstack/runbook/api/runbooks/", {"slug": "s" * 70000}), "slug")
    _refused(agent.rest("POST", "/smallstack/runbook/api/runbooks/", {"slug": "ok-rb", "name": "n" * 201}), "name")
    assert not Runbook.objects.exists()


def test_rest_tag_names_longer_than_a_tag_are_refused(root, agent):
    from apps.blog import service
    from apps.blog.models import Tag

    blog = service.create_blog(name="Store blog", owner=root)
    post = service.create_post(blog, title="Post", author=root, actor=root)
    resp = agent.rest("PATCH", f"/smallstack/api/blog/posts/{post.pk}/", {"tag_names": "t" * 70})
    _refused(resp, "tag_names")
    assert not Tag.objects.exists()
    resp = agent.rest("PATCH", f"/smallstack/api/blog/posts/{post.pk}/", {"tag_names": "t" * 60})
    assert resp.status_code == 200
    assert Tag.objects.get().name == "t" * 60


@pytest.mark.parametrize("path", ["/smallstack/api/webhooks/endpoints/", "/smallstack/api/webhooks/receivers/"])
def test_rest_webhook_secret_longer_than_its_column_is_refused(agent, path):
    body = {"name": "store", "secret": "s" * 101, "target_url": "https://example.com/h", "slug": "store"}
    _refused(agent.rest("POST", path, body), "secret")


def test_rest_webhook_target_url_with_a_bidi_host_is_refused(agent):
    from apps.webhooks.models import WebhookEndpoint

    resp = agent.rest(
        "POST", "/smallstack/api/webhooks/endpoints/", {"name": "bidi", "target_url": "https://p1‮gnp.exe/h"}
    )
    _refused(resp, "target_url")
    assert not WebhookEndpoint.objects.exists()


# ---- the repros, over MCP -------------------------------------------------------


@pytest.mark.parametrize(("argument", "value"), [("key", "k" * 201), ("title", "t" * 201), ("source", "s" * 101)])
def test_mcp_runbook_document_values_longer_than_their_column_are_refused(root, agent, argument, value):
    from apps.runbook import service
    from apps.runbook.models import Document

    service.create_runbook("store-ops", owner=root)
    args = {"runbook": "store-ops", "key": "doc", "body": "hello", argument: value}
    error = agent.tool_refusal("runbook_put_document", args)
    assert error["code"] == "invalid_argument"
    assert argument in error["message"] or "key" in error["message"]
    assert not Document.objects.exists()


def test_mcp_tag_names_and_webhook_secret_are_refused(root, agent):
    from apps.blog import service

    blog = service.create_blog(name="Store blog", owner=root)
    post = service.create_post(blog, title="Post", author=root, actor=root)
    error = agent.tool_refusal("update_blog_post", {"id": str(post.pk), "tag_names": "t" * 70})
    assert error["code"] in ("invalid_argument", "validation_error")
    error = agent.tool_refusal(
        "create_webhook", {"name": "s", "target_url": "https://example.com/h", "secret": "s" * 101}
    )
    assert error["code"] in ("invalid_argument", "validation_error")
    assert "secret" in str(error)


@pytest.mark.django_db(transaction=True)  # the refused INSERT ends a Postgres transaction
def test_a_cleaned_name_that_collides_with_another_is_a_409_not_a_500(root, agent):
    """The form checks uniqueness on the name as sent (``p1\\u202eops``); the
    save stores it cleaned (``p1ops``), which another view already has. The
    constraint is the last word, and its refusal is a conflict, not a 500."""
    from apps.calendar.models import SavedCalendarView

    SavedCalendarView.objects.create(owner=root, name="p1ops", datasets=[])
    other = SavedCalendarView.objects.create(owner=root, name="Other", datasets=[])
    resp = agent.rest("PATCH", f"/smallstack/api/calendar/views/{other.pk}/", {"name": "p1‮ops"})
    assert resp.status_code == 409, resp.content
    assert resp.json()["error"]["code"] == "conflict"
    other.refresh_from_db()
    assert other.name == "Other"
