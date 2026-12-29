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


# -- OPS50: a change that would break a rate built on a metric is refused, naming it ---------


@pytest.fixture
def rate_parts(staff):
    errors = Metric(key="r2_errors", name="Errors", dataset="smallstack_requests", period_field="timestamp")
    errors.save()
    total = Metric(key="r2_requests", name="Requests", dataset="smallstack_requests", period_field="timestamp")
    total.save()
    rate = Metric(
        key="r2_error_rate",
        name="Error rate",
        source="rate",
        numerator="r2_errors",
        denominator="r2_requests",
        format="percent",
    )
    rate.save()
    return errors, total, rate


def _rate_still_works(staff):
    from apps.dashboards.metrics import evaluate, request_for

    result = evaluate(Metric.objects.get(key="r2_error_rate"), request_for(staff), period="last_7")
    return result.error is None


class TestRatePartChanges:
    def test_page_refuses_and_names_the_rate(self, client, staff, rate_parts):
        _errors, total, _rate = rate_parts
        client.force_login(staff)
        from django.urls import reverse

        url = reverse("dashboards/metrics-update", kwargs={"pk": total.pk})
        response = client.post(
            url,
            {
                "name": "Requests",
                "key": "r2_requests",
                "source": "dataset",
                "dataset": "smallstack_requests",
                "agg": "count",
                "period_field": "",
                "format": "number",
                "filter_tree": "{}",
                "thresholds": "[]",
                "visibility": "shared",
            },
        )
        assert response.status_code == 200
        text = " ".join(str(e) for e in response.context["form"].errors.get("period_field", []))
        assert "Error rate" in text, response.context["form"].errors
        assert Metric.objects.get(pk=total.pk).period_field == "timestamp"
        assert _rate_still_works(staff)

    def test_rest_refuses_and_names_the_rate(self, staff, rate_parts):
        _errors, total, _rate = rate_parts
        resp = _bearer(staff).patch(
            f"/smallstack/api/dashboards/metrics/{total.pk}/", json.dumps({"period_field": ""}), "application/json"
        )
        assert resp.status_code == 400 and "Error rate" in json.dumps(resp.json()), resp.json()
        assert Metric.objects.get(pk=total.pk).period_field == "timestamp"
        assert _rate_still_works(staff)

    def test_mcp_refuses_and_names_the_rate(self, staff, rate_parts):
        errors, _total, _rate = rate_parts
        is_error, out = _mcp(staff)("update_metric", key=errors.key, period_field="")
        assert is_error and "Error rate" in json.dumps(out), out
        assert Metric.objects.get(pk=errors.pk).period_field == "timestamp"
        assert _rate_still_works(staff)

    def test_other_breaking_changes(self, staff, rate_parts):
        from django.core.exceptions import ValidationError

        errors, total, _rate = rate_parts
        for field, value in (("key", "r2_renamed"), ("owner", staff)):
            m = Metric.objects.get(pk=total.pk)
            setattr(m, field, value)
            with pytest.raises(ValidationError) as caught:
                m.full_clean()
            assert "Error rate" in " ".join(caught.value.messages)

    def test_harmless_edits_and_a_period_change_on_both_sides_pass(self, staff, rate_parts):
        errors, total, _rate = rate_parts
        total.name = "All requests"
        total.full_clean()
        total.save()
        # Another date column on one side keeps both sides time-dependent.
        errors.period_field = "timestamp"
        errors.full_clean()

    def test_an_already_broken_rate_doesnt_block_an_unrelated_edit(self, staff, rate_parts):
        errors, total, _rate = rate_parts
        Metric.objects.filter(pk=total.pk).update(period_field="")  # broken before this fix existed
        errors.description = "5xx responses"
        errors.full_clean()

    def test_a_rate_the_writer_cant_see_is_counted_not_named(self, staff, member, rate_parts):
        from apps.smallstack.scopes import writing_as

        errors, total, rate = rate_parts
        Metric.objects.filter(pk=rate.pk).update(owner=staff)  # staff's personal rate over shared parts
        m = Metric.objects.get(pk=total.pk)
        m.period_field = ""
        from django.core.exceptions import ValidationError

        with writing_as(member), pytest.raises(ValidationError) as caught:
            m.full_clean()
        text = " ".join(caught.value.messages)
        assert "Error rate" not in text and "1 rate you can't see" in text


# -- OPS54: a percentage changes in points, on every surface ------------------------------


@pytest.fixture
def error_rate():
    from datetime import timedelta

    from apps.dashboards.weeks import this_week

    def summed(key):
        m = Metric(key=key, name=key.title(), source="manual", agg="sum")
        m.save()
        return m

    top, bottom = summed("r2_fails"), summed("r2_runs")
    last, before = this_week() - timedelta(weeks=1), this_week() - timedelta(weeks=2)
    for day, fails in ((last, "34"), (before, "28")):
        record_entry(top, day, Decimal(fails))
        record_entry(bottom, day, Decimal("1000"))
    rate = Metric(key="r2_fail_rate", name="Fail rate", source="rate", numerator=top.key, denominator=bottom.key)
    rate.format = "percent"
    rate.save()
    return rate


class TestPercentChangesInPoints:
    def test_delta_reads_points_for_a_percentage_only(self):
        from apps.dashboards.comparison import delta
        from apps.dashboards.metrics import MetricResult

        def r(v):
            return MetricResult(value=v, display="")

        assert delta(r(3.4), r(2.8), "last week", "percent") == {
            "dir": "up",
            "text": "0.6 pts vs last week",
            "by": "points",
        }
        assert delta(r(2.0), r(3.0), "last week", "percent")["text"] == "1.0 pt vs last week"
        assert delta(r(3.4), r(0), "last week", "percent")["text"] == "3.4 pts vs last week"
        assert delta(r(3.42), r(3.4), "last week", "percent")["text"] == "Under 0.1 pts vs last week"
        assert delta(r(3.4), r(2.8), "last week") == {"dir": "up", "text": "21% vs last week", "by": "percent"}

    def test_rest_mcp_and_page_agree(self, staff, error_rate):
        rest = _bearer(staff)
        value = rest.get(f"/smallstack/dashboards/api/metrics/{error_rate.key}/value/?period=pwtd").json()
        assert value["display"] == "3.4%" and value["comparison"]["text"].startswith("0.6 pts vs")
        assert value["comparison"]["by"] == "points" and value["comparison"]["previous"] == "2.8%"
        _err, out = _mcp(staff)("metric_value", key=error_rate.key, period="pwtd")
        assert out["comparison"]["text"] == value["comparison"]["text"]
        client = Client()
        client.force_login(staff)
        html = client.get(error_rate.get_absolute_url() + "?period=pwtd").content.decode()
        assert value["comparison"]["text"] in html and "21%" not in html

    def test_a_goal_on_a_rate_and_its_week_change_read_points(self, staff, error_rate):
        from apps.dashboards.models import GoalList

        g = GoalList(
            name="R2 goals",
            slug="r2-goals",
            sections=[{"title": "", "goals": [{"metric": error_rate.key, "target": {"op": "<=", "value": 3}}]}],
        )
        g.save()
        rest = _bearer(staff)
        goals = rest.get("/smallstack/dashboards/api/goals/r2-goals/values/?period=pwtd").json()
        goal = goals["sections"][0]["goals"][0]
        assert goal["change"]["text"].startswith("0.6 pts") and goal["change"]["by"] == "points", goal
        _err, out = _mcp(staff)("goal_list_values", goal_list="r2-goals", period="pwtd")
        assert out["sections"][0]["goals"][0]["change"] == goal["change"]
        client = Client()
        client.force_login(staff)
        from datetime import timedelta

        from apps.dashboards.weeks import this_week

        week = (this_week() - timedelta(weeks=1)).isoformat()
        html = client.get(f"/smallstack/dashboards/g/r2-goals/weeks/?week={week}").content.decode()
        assert "0.6 pts" in html and "21%" not in html


# -- OPS26: reading a request count doesn't move it -----------------------------------------


class TestReadingTheLogDoesntCountItself:
    def test_polling_a_requests_metric_leaves_it_still(self, staff):
        from apps.activity.models import RequestLog

        Metric(key="r2_total", name="Total requests", dataset="smallstack_requests", period_field="timestamp").save()
        call, rest = _mcp(staff), _bearer(staff)
        rest.get("/smallstack/api/")  # ordinary traffic, counted
        readings = []
        for _ in range(3):
            _err, out = call("metric_value", key="r2_total", period="today")
            readings.append(out["value"])
            readings.append(rest.get("/smallstack/dashboards/api/metrics/r2_total/value/?period=today").json()["value"])
        assert len(set(readings)) == 1, readings
        # The polls are still in the log, marked, for the Activity pages and the admin.
        assert RequestLog.objects.filter(path="/mcp", reads_log=True).count() == 3
        assert RequestLog.objects.filter(path__endswith="/r2_total/value/", reads_log=True).count() == 3
        # Other traffic is counted as before.
        before = readings[0]
        rest.get("/smallstack/api/")
        assert rest.get("/smallstack/dashboards/api/metrics/r2_total/value/?period=today").json()["value"] == before + 1

    def test_a_request_that_doesnt_read_it_isnt_marked(self, staff):
        from apps.activity.models import RequestLog

        _mcp(staff)("list_metrics")
        assert RequestLog.objects.filter(path="/mcp").get().reads_log is False


# -- OPS24: a count over a period in which nothing happened can read no data ---------------


def _failed_jobs(empty_as_no_data=True):
    from apps.dashboards.models import GoalList

    m = Metric(
        key="r2_failed",
        name="Failed",
        dataset="smallstack_requests",
        period_field="timestamp",
        filter_tree={"field": "status_code", "op": ">=", "value": 500},
        empty_as_no_data=empty_as_no_data,
    )
    m.save()
    g = GoalList(
        name="R2 ops",
        slug="r2-ops",
        default_period="today",
        sections=[{"title": "", "goals": [{"metric": m.key, "target": {"op": "<=", "value": 0}}]}],
    )
    g.save()
    return m


def _goal_everywhere(staff):
    """The goal's (value, status) on REST, MCP and the page."""
    rest = _bearer(staff)
    r = rest.get("/smallstack/dashboards/api/goals/r2-ops/values/?period=today").json()["sections"][0]["goals"][0]
    _err, out = _mcp(staff)("goal_list_values", goal_list="r2-ops", period="today")
    m = out["sections"][0]["goals"][0]
    client = Client()
    client.force_login(staff)
    html = client.get("/smallstack/dashboards/g/r2-ops/?period=today").content.decode()
    return (r["value"], r["status"]), (m["value"], m["status"]), html


class TestNothingHappenedIsNoData:
    def test_no_rows_reads_no_data_on_every_surface(self, staff):
        _failed_jobs()
        rest, mcp, html = _goal_everywhere(staff)
        assert rest == (None, "none") and mcp == rest
        assert "No data" in html
        value = _bearer(staff).get("/smallstack/dashboards/api/metrics/r2_failed/value/?period=today").json()
        assert value["value"] is None and value["display"] == "—"

    def test_rows_and_none_failing_reads_zero_on_target(self, staff):
        from apps.activity.models import RequestLog

        _failed_jobs()
        RequestLog.objects.create(path="/job", method="POST", status_code=200, response_time_ms=5)
        rest, mcp, _html = _goal_everywhere(staff)
        assert rest == (0, "pass") and mcp == rest
        RequestLog.objects.create(path="/job", method="POST", status_code=500, response_time_ms=5)
        rest, mcp, _html = _goal_everywhere(staff)
        assert rest == (1, "fail") and mcp == rest

    def test_off_by_default_a_count_of_nothing_is_zero(self, staff):
        _failed_jobs(empty_as_no_data=False)
        rest, mcp, _html = _goal_everywhere(staff)
        assert rest == (0, "pass") and mcp == rest

    def test_trend_and_weeks_mark_empty_buckets(self, staff):
        from datetime import timedelta

        from apps.activity.models import RequestLog
        from apps.dashboards.metrics import request_for
        from apps.dashboards.weeks import this_week, weekly_values

        m = _failed_jobs()
        RequestLog.objects.create(path="/job", method="POST", status_code=200, response_time_ms=5)
        values = weekly_values(m, request_for(staff), this_week() - timedelta(weeks=1), 2)["values"]
        assert values == {this_week() - timedelta(weeks=1): None, this_week(): 0}
        trend = _bearer(staff).get("/smallstack/dashboards/api/metrics/r2_failed/trend/?period=last_7&grain=day")
        points = trend.json()["points"]
        assert points[-1]["value"] == 0 and all(p["value"] is None for p in points[:-1]), points

    def test_the_option_round_trips_on_rest_mcp_and_the_page(self, staff):
        m = _failed_jobs(empty_as_no_data=False)
        rest = _bearer(staff)
        got = rest.patch(
            f"/smallstack/api/dashboards/metrics/{m.pk}/", json.dumps({"empty_as_no_data": True}), "application/json"
        )
        assert got.status_code == 200 and Metric.objects.get(pk=m.pk).empty_as_no_data is True
        is_error, _out = _mcp(staff)("update_metric", key=m.key, empty_as_no_data=False)
        assert not is_error and Metric.objects.get(pk=m.pk).empty_as_no_data is False
        from django.urls import reverse

        client = Client()
        client.force_login(staff)
        url = reverse("dashboards/metrics-update", kwargs={"pk": m.pk})
        assert 'name="empty_as_no_data"' in client.get(url).content.decode()
        data = {
            "name": "Failed",
            "key": m.key,
            "source": "dataset",
            "dataset": "smallstack_requests",
            "agg": "count",
            "period_field": "timestamp",
            "format": "number",
            "filter_tree": json.dumps(m.filter_tree),
            "thresholds": "[]",
            "visibility": "shared",
            "empty_as_no_data": "on",
        }
        assert client.post(url, data).status_code == 302
        assert Metric.objects.get(pk=m.pk).empty_as_no_data is True


# -- evaluation 56 round 2 (H2-7): the delete page of a rate's part says one thing ----------------


def test_the_delete_page_of_a_rates_part_doesnt_also_say_nothing_uses_it(staff, rate_parts):
    errors, _total, _rate = rate_parts
    client = Client()
    client.force_login(staff)
    html = client.get(f"/smallstack/dashboards/metrics/{errors.pk}/delete/").content.decode()
    assert "1 rate uses it" in html and "Error rate" in html
    assert "Nothing uses this metric" not in html
    assert "No dashboard, report or goal list uses it" in html
