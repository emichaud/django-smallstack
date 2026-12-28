"""Carried metric notes, evaluation 56 round 2 (OPS24, OPS26, OPS50, OPS52, OPS54):
each driven over the page, REST and MCP so the surfaces agree."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.entries import record_entry
from apps.dashboards.models import Metric, MetricEntry
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def staff():
    return User.objects.create_user("r2-staff", password="x", is_staff=True)


@pytest.fixture
def member():
    return User.objects.create_user("r2-member", password="x")


def _bearer(user, level="staff"):
    _obj, raw = APIToken.create_token(user=user, name=f"r2-{level}", access_level=level)
    return Client(headers={"authorization": f"Bearer {raw}"})


def _mcp(user):
    client = _bearer(user)

    def call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return call


def manual(key="csat", owner=None):
    m = Metric(key=key, name=key.title(), source="manual", agg="latest", owner=owner)
    m.save()
    return m


# -- OPS52: REST removes a hand-entered value, as MCP and the page do ------------------


class TestRestDeletesAValue:
    URL = "/smallstack/dashboards/api/metrics/{key}/entries/{day}/"

    def test_delete_removes_the_value_and_says_so(self, staff):
        m = manual()
        record_entry(m, date(2026, 1, 5), Decimal("4.5"))
        rest = _bearer(staff)
        first = rest.delete(self.URL.format(key=m.key, day="2026-01-05"))
        assert first.status_code == 200 and first.json() == {"key": m.key, "date": "2026-01-05", "deleted": True}
        assert not MetricEntry.objects.filter(metric=m).exists()
        listed = rest.get(f"/smallstack/dashboards/api/metrics/{m.key}/entries/").json()
        assert listed["entries"] == []
        again = rest.delete(self.URL.format(key=m.key, day="2026-01-05"))
        assert again.status_code == 200 and again.json()["deleted"] is False

    def test_same_refusals_as_mcp(self, staff, member):
        m = manual()
        record_entry(m, date(2026, 1, 5), Decimal("4.5"))
        # member can see a shared metric but not edit it: refused, like metric_delete_value.
        refused = _bearer(member, "readwrite").delete(self.URL.format(key=m.key, day="2026-01-05"))
        is_error, out = _mcp(member)("metric_delete_value", key=m.key, date="2026-01-05")
        assert refused.status_code == 403 and is_error
        assert MetricEntry.objects.filter(metric=m).count() == 1
        # a read-only token can't write
        assert _bearer(staff, "readonly").delete(self.URL.format(key=m.key, day="2026-01-05")).status_code == 403
        # a bad date and a metric that isn't entered by hand
        assert _bearer(staff).delete(self.URL.format(key=m.key, day="05-01-2026")).status_code == 400
        Metric(key="plain", name="Plain", dataset="smallstack_requests").save()
        assert _bearer(staff).delete(self.URL.format(key="plain", day="2026-01-05")).status_code == 400
        assert _bearer(staff).delete(self.URL.format(key="nope", day="2026-01-05")).status_code == 404
        assert MetricEntry.objects.filter(metric=m).count() == 1

    def test_a_session_delete_needs_the_csrf_header(self, staff):
        m = manual()
        record_entry(m, date(2026, 1, 5), Decimal("4.5"))
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(staff)
        assert strict.delete(self.URL.format(key=m.key, day="2026-01-05")).status_code == 403
        assert MetricEntry.objects.filter(metric=m).count() == 1

    def test_openapi_lists_the_route(self, staff):
        paths = _bearer(staff).get("/api/schema/openapi.json").json()["paths"]
        assert "delete" in paths["/smallstack/dashboards/api/metrics/{key}/entries/{date}/"]
