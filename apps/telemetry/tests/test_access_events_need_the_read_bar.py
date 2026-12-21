"""G5-2/c1149 (minors-notes C2-6): the access events in the log (who was added
to which group, logged under ``apps.access``) are read only by those who may
read access (``accounts.view_user``), as on the Access pages, REST and MCP. A
staff account without it gets every other record from the log viewer, REST,
MCP and the dataset, and none of these. Driven over each surface."""

from __future__ import annotations

import logging

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils import timezone

from apps.smallstack.tests.agent_client import Agent
from apps.telemetry.models import LogRecord

pytestmark = pytest.mark.django_db

SECRET = "c26_SECRETGRP"


def _record(logger_name: str, message: str) -> LogRecord:
    return LogRecord.objects.create(
        ts=timezone.now(),
        level="WARNING",
        level_no=logging.WARNING,
        logger=logger_name,
        message=message,
        extra={"group": SECRET},
    )


@pytest.fixture
def records(db):
    event = _record("apps.access.record", f"access: admin added c26_subj to group '{SECRET}'")
    other = _record("apps.webhooks.tasks", f"webhooks: delivery for {SECRET} retried")
    return event, other


def _staff(name: str, *, reader: bool):
    user = get_user_model().objects.create_user(name, f"{name}@example.com", "pw-123456", is_staff=True)
    if reader:
        user.user_permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="view_user"))
    return user


def _page_client(user) -> Client:
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    return client


def test_log_page_hides_access_events_without_the_read_bar(records):
    event, other = records
    page = _page_client(_staff("c26_plain", reader=False)).get(f"/smallstack/logs/?q={SECRET}")
    assert page.status_code == 200
    html = page.content.decode()
    assert "webhooks: delivery" in html and "added c26_subj" not in html
    detail = _page_client(_staff("c26_plain2", reader=False)).get(f"/smallstack/logs/{event.pk}/")
    assert detail.status_code == 404


def test_log_page_shows_them_to_a_reader(records):
    html = _page_client(_staff("c26_reader", reader=True)).get(f"/smallstack/logs/?q={SECRET}").content.decode()
    assert "added c26_subj" in html and "webhooks: delivery" in html


def test_rest_hides_access_events_without_the_read_bar(records):
    event, other = records
    agent = Agent(_staff("c26_rest", reader=False))
    rows = agent.rest("GET", f"/api/logger/records/?search={SECRET}").json()["records"]
    assert [r["id"] for r in rows] == [other.pk]
    assert agent.rest("GET", f"/api/logger/records/{event.pk}/").status_code == 404
    reader = Agent(_staff("c26_rest_reader", reader=True))
    rows = reader.rest("GET", f"/api/logger/records/?search={SECRET}").json()["records"]
    assert sorted(r["id"] for r in rows) == sorted([event.pk, other.pk])


def test_mcp_hides_access_events_without_the_read_bar(records):
    event, other = records
    agent = Agent(_staff("c26_mcp", reader=False))
    found = agent.tool("logs_search", {"search": SECRET})
    assert [r["id"] for r in found["records"]] == [other.pk]
    assert agent.tool_refusal("logs_get", {"id": event.pk})["code"] == "not_found"
    reader = Agent(_staff("c26_mcp_reader", reader=True))
    found = reader.tool("logs_search", {"search": SECRET})
    assert sorted(r["id"] for r in found["records"]) == sorted([event.pk, other.pk])
    assert reader.tool("logs_get", {"id": event.pk})["id"] == event.pk


def test_the_log_records_dataset_hides_them_too(records):
    _event, other = records
    agent = Agent(_staff("c26_ds", reader=False))
    resp = agent.rest("GET", f"/smallstack/datasets/smallstack_log_records/?message={SECRET}")
    assert resp.status_code == 200, resp.content
    messages = [r["message"] for r in resp.json()["results"]]
    assert messages == [other.message]
