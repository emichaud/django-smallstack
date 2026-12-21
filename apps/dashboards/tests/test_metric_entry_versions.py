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


def _correction_form(client, metric, day):
    parser = _FormFields()
    parser.feed(client.get(f"{metric.get_absolute_url()}?edit={day.isoformat()}").content.decode())
    form = next(f for f in parser.forms if any(n == "_row_version" for n, _ in f["fields"]))
    return form["attrs"]["action"], {name: value for name, value in form["fields"]}


@pytest.mark.parametrize("other_day_has_a_value", [False, True])
def test_moving_a_value_to_another_date_saves_as_before(client, other_day_has_a_value):
    """G5-3: the version is the entry the form was opened on. Changing the date
    while correcting saved to the new date on 32412ae7, and does again (C2-21
    checked the entry at the posted date, so it refused)."""
    admin = get_user_model().objects.create_superuser("g53-admin", "g53@example.com", "pw-123456")
    client.force_login(admin)
    metric = Metric.objects.create(name="Users", key="g5_users", source=SOURCE_MANUAL, created_by=admin)
    record_entry(metric, DAY, Decimal(10), "seed", by=admin)
    if other_day_has_a_value:
        record_entry(metric, date(2026, 12, 2), Decimal(5), "other", by=admin)
    action, data = _correction_form(client, metric, DAY)
    data.update(date="2026-12-02", value="12")
    resp = client.post(action, data, follow=True)
    assert "Someone saved this" not in resp.content.decode() and "deleted since" not in resp.content.decode()
    assert MetricEntry.objects.get(metric=metric, date=date(2026, 12, 2)).value == Decimal(12)


def test_a_refused_correction_keeps_what_was_typed(client):
    admin = get_user_model().objects.create_superuser("g53-keep", "g53k@example.com", "pw-123456")
    client.force_login(admin)
    metric = Metric.objects.create(name="Users", key="g5_keep", source=SOURCE_MANUAL, created_by=admin)
    record_entry(metric, DAY, Decimal(10), "seed", by=admin)
    action, data = _correction_form(client, metric, DAY)
    Agent(admin).tool("metric_record_value", {"key": "g5_keep", "date": DAY.isoformat(), "value": 42})
    data.update(value="11.5", note="my typed note")
    resp = client.post(action, data, follow=True)
    html = resp.content.decode()
    assert "Someone saved this since you opened it" in html
    parser = _FormFields()
    parser.feed(html)
    shown = {n: v for n, v in next(f for f in parser.forms if any(n == "value" for n, _ in f["fields"]))["fields"]}
    assert (shown["value"], shown["note"], shown["date"]) == ("11.5", "my typed note", DAY.isoformat())
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(42)


def test_a_second_save_after_a_refusal_is_refused_too(client):
    """G6-1: the refused page came back with the typed value but the row's
    current version, so pressing Save again overwrote the agent's value. It
    keeps the version first read, as every other edit page does."""
    admin = get_user_model().objects.create_superuser("g61-admin", "g61@example.com", "pw-123456")
    client.force_login(admin)
    metric = Metric.objects.create(name="Users", key="g6_users", source=SOURCE_MANUAL, created_by=admin)
    record_entry(metric, DAY, Decimal(10), "seed", by=admin)
    action, data = _correction_form(client, metric, DAY)
    Agent(admin).tool("metric_record_value", {"key": "g6_users", "date": DAY.isoformat(), "value": 42})
    data["note"] = "note fix"
    first = client.post(action, data, follow=True).content.decode()
    assert "Someone saved this since you opened it" in first
    parser = _FormFields()
    parser.feed(first)
    again = {n: v for n, v in next(f for f in parser.forms if any(n == "value" for n, _ in f["fields"]))["fields"]}
    second = client.post(action, again, follow=True).content.decode()  # the second click
    assert "Someone saved this since you opened it" in second
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(42)
