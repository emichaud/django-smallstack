"""Gate G1-5 (minors-notes C4): the metric page's plain new-value form (no
``?edit=``) replaced the value of a date that already had one, a value the
form never showed (an agent may have recorded it after the page loaded). C1-8
refused that for a moved correction; the new-value form now does the same:
nothing is saved, and the form comes back as a correction of that date with
what was typed, so Save change replaces it, checked against the version shown
then. The agent paths (``metric_record_value``, REST entries) still replace."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.entries import record_entry
from apps.dashboards.models import SOURCE_MANUAL, Metric, MetricEntry
from apps.smallstack.tests.agent_client import Agent
from apps.smallstack.tests.test_row_versions import _FormFields

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 2)


@pytest.fixture
def setup(client):
    admin = get_user_model().objects.create_superuser("c4-man", "c4m@example.com", "pw-123456")
    client.force_login(admin)
    metric = Metric.objects.create(name="Signups", key="c4_signups", source=SOURCE_MANUAL, created_by=admin)
    record_entry(metric, DAY, Decimal(20), "seed", by=admin)
    return client, admin, metric


def _new_value_form(client, metric):
    parser = _FormFields()
    parser.feed(client.get(metric.get_absolute_url()).content.decode())
    form = next(f for f in parser.forms if (f["attrs"].get("action") or "").endswith("/entries/"))
    data = {name: value for name, value in form["fields"]}
    assert "_row_version" not in data
    return form["attrs"]["action"], data


def _correction_fields(html):
    parser = _FormFields()
    parser.feed(html)
    form = next(f for f in parser.forms if any(n == "_row_version" for n, _ in f["fields"]))
    return form["attrs"]["action"], {name: value for name, value in form["fields"]}


def test_a_new_value_for_a_taken_date_is_refused_and_offered_as_a_correction(setup):
    client, _, metric = setup
    action, data = _new_value_form(client, metric)
    resp = client.post(action, {**data, "date": DAY.isoformat(), "value": "33", "note": "typed"}, follow=True)
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(20)
    html = resp.content.decode()
    assert "already has a value (20)" in html and "Nothing was saved" in html
    assert resp.redirect_chain[-1][0].endswith(f"?edit={DAY.isoformat()}#me-value")
    action, fields = _correction_fields(html)
    assert fields["value"] == "33" and fields["note"] == "typed" and fields["date"] == DAY.isoformat()
    client.post(action, fields)  # Save change: the confirmation
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(33)


def test_the_offered_correction_is_refused_if_an_agent_records_meanwhile(setup):
    client, admin, metric = setup
    action, data = _new_value_form(client, metric)
    resp = client.post(action, {**data, "date": DAY.isoformat(), "value": "33"}, follow=True)
    action, fields = _correction_fields(resp.content.decode())
    Agent(admin).tool("metric_record_value", {"key": "c4_signups", "date": DAY.isoformat(), "value": 44})
    client.post(action, fields)
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(44)


def test_a_crafted_correction_without_its_version_is_refused_too(setup):
    client, _, metric = setup
    action, data = _new_value_form(client, metric)
    post = {**data, "date": DAY.isoformat(), "value": "55", "opened_date": "2026-12-01"}
    client.post(action, post)
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(20)


def test_a_new_date_still_saves_and_agents_still_replace(setup):
    client, admin, metric = setup
    action, data = _new_value_form(client, metric)
    client.post(action, {**data, "date": "2026-12-03", "value": "7"})
    assert MetricEntry.objects.get(metric=metric, date=date(2026, 12, 3)).value == Decimal(7)
    Agent(admin).tool("metric_record_value", {"key": "c4_signups", "date": DAY.isoformat(), "value": 21})
    assert MetricEntry.objects.get(metric=metric, date=DAY).value == Decimal(21)
