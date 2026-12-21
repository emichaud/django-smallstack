"""G3-4: correcting a hand-entered value (?edit=<date>) carries the entry's row
version. The page opens the correction, an agent records a value for that date
over /mcp, the person changes only the note and saves what the page rendered:
refused, and the agent's value stands."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.entries import record_entry
from apps.dashboards.models import SOURCE_MANUAL, Metric, MetricEntry
from apps.smallstack.tests.agent_client import Agent
from apps.smallstack.tests.test_row_versions import _FormFields

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 1)


def test_a_correction_doesnt_put_back_a_value_an_agent_recorded(client):
    admin = get_user_model().objects.create_superuser("g34-admin", "g34@example.com", "pw-123456")
    client.force_login(admin)
    metric = Metric.objects.create(name="Users", key="g3_users", source=SOURCE_MANUAL, created_by=admin)
    record_entry(metric, DAY, Decimal(10), "seed", by=admin)
    page = client.get(f"{metric.get_absolute_url()}?edit={DAY.isoformat()}").content.decode()
    parser = _FormFields()
    parser.feed(page)
    form = next(
        f
        for f in parser.forms
        if (f["attrs"].get("action") or "").endswith("/entries/save/") or ["value", "10"] in f["fields"]
    )
    data = {name: value for name, value in form["fields"]}
    assert "_row_version" in data and data["value"] == "10"
    Agent(admin).tool("metric_record_value", {"key": "g3_users", "date": DAY.isoformat(), "value": 42})
    data["note"] = "typed note"
    resp = client.post(form["attrs"]["action"], data, follow=True)
    assert "Someone saved this since you opened it" in resp.content.decode()
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(42)
    # opened afresh, the correction goes through
    page = client.get(f"{metric.get_absolute_url()}?edit={DAY.isoformat()}").content.decode()
    version = re.search(r'name="_row_version" value="([^"]+)"', page).group(1)
    client.post(form["attrs"]["action"], {**data, "value": "43", "_row_version": version})
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(43)
