"""G1-6: a REST write naming a field the form disables (a code-defined job's
definition) lists it in ``ignored`` instead of a bare 200 that reads as applied."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model

from apps.scheduler.models import ScheduledJob
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db


def test_a_disabled_field_sent_over_rest_is_named_as_ignored(client):
    staff = get_user_model().objects.create_user("g16-staff", password="pw", is_staff=True, is_superuser=True)
    raw = APIToken.create_token(user=staff, name="t", access_level="staff")[1]
    job = ScheduledJob.objects.create(
        name="nightly", task_path="apps.tasks.tasks.noop", schedule_type="interval", interval_spec="1d"
    )
    resp = client.patch(
        f"/smallstack/api/scheduler/jobs/{job.pk}/",
        data=json.dumps({"description": "AGENT g1", "interval_spec": "2d", "bogus": 1}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert resp.status_code == 200, resp.content
    assert resp.json()["ignored"] == ["bogus", "description"]
    job.refresh_from_db()
    assert (job.description, job.interval_spec) == ("", "2d")


def test_a_disabled_field_sent_over_mcp_is_named_as_ignored():
    """G3-7: MCP update_schedule dropped the same fields with a plain success."""
    from apps.smallstack.tests.agent_client import Agent

    staff = get_user_model().objects.create_user("g37-staff", password="pw", is_staff=True, is_superuser=True)
    job = ScheduledJob.objects.create(
        name="nightly", task_path="apps.tasks.tasks.noop", schedule_type="interval", interval_spec="1d"
    )
    result = Agent(staff).tool(
        "update_schedule", {"id": job.pk, "description": "AGENT", "name": "renamed?", "interval_spec": "2d"}
    )
    assert result["ignored"] == ["description", "name"]
    job.refresh_from_db()
    assert (job.description, job.name, job.interval_spec) == ("", "nightly", "2d")
