"""What an agent reads about filter values, and how a filter reads back.

Test Lab evaluation 49 (T3-1, G1-6, T3-2, T3-5, G3-2, T3-10, G3-3): the value
grammar (whole days, relative days, HH:MM, isnull on text) was on one
unpublished tool and nowhere an agent building a dashboard looks; a filter's
reading dropped a midnight time and put a relative day backwards; and "today"
was the viewer's today. Every test here drives the real road: ``/mcp`` over
HTTP, the REST routes, the dashboards tools.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.db.models import F, TimeField
from django.db.models.functions import Cast
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.activity.models import RequestLog
from apps.datasets.filter_tree import FILTER_GRAMMAR_DOC, compile_filter_tree, describe_filter_tree
from apps.datasets.registry import dataset

User = get_user_model()
KEY = "t_grammar_log"

pytestmark = pytest.mark.django_db


@dataset(
    KEY,
    label="Grammar log",
    description="Request rows for the grammar tests.",
    columns=["path", "method", "status_code", "response_time_ms", "timestamp", ("at_time", "time")],
    filterable=["path", "method", "status_code", "response_time_ms", "timestamp", "at_time"],
    enable_api=True,
    enable_mcp=True,
    mcp_access="readonly",
)
def _grammar_log(request=None):
    return RequestLog.objects.annotate(at_time=Cast(F("timestamp"), output_field=TimeField()))


# -- helpers --------------------------------------------------------------------------------------


@pytest.fixture
def admin(db):
    return User.objects.create_superuser(username="g_admin", email="g@example.com", password="x")


@pytest.fixture
def bearer(admin):
    from apps.smallstack.models import APIToken

    _token, raw = APIToken.create_token(user=admin, name="grammar", access_level="staff")
    return f"Bearer {raw}"


def _rpc(bearer: str, method: str, params: dict | None = None) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = Client().post(
        "/mcp",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_HOST="localhost",
        HTTP_AUTHORIZATION=bearer,
    )
    assert resp.status_code == 200, resp.content
    return resp.json()


def _call(bearer: str, name: str, arguments: dict) -> Any:
    result = _rpc(bearer, "tools/call", {"name": name, "arguments": arguments})["result"]
    return json.loads(result["content"][0]["text"])


def _row(at: datetime, path: str = "/g") -> RequestLog:
    row = RequestLog.objects.create(path=path, method="GET", status_code=200, response_time_ms=5)
    RequestLog.objects.filter(pk=row.pk).update(timestamp=at)
    return row


# -- T3-1: every tool that takes a filter tree teaches the grammar --------------------------------

#: The tools an agent builds dashboards with, each taking a filter_tree.
_TREE_TOOLS = {
    f"query_dataset_{KEY}",
    "metric_preview",
    "create_metric",
    "update_metric",
    "create_component",
    "update_component",
    "dashboard_add_card",
    "card_preview",
}


def test_every_tool_taking_a_filter_tree_teaches_the_value_grammar(bearer):
    tools = _rpc(bearer, "tools/list")["result"]["tools"]
    takes_tree = {
        t["name"]: t["inputSchema"]["properties"]["filter_tree"].get("description", "")
        for t in tools
        if "filter_tree" in (t.get("inputSchema") or {}).get("properties", {})
    }
    assert _TREE_TOOLS <= set(takes_tree), _TREE_TOOLS - set(takes_tree)
    for name, text in takes_tree.items():
        for must in ("today-30d", "whole day", "HH:MM", "includes both ends", "on a text column", "site's time zone"):
            assert must in text, f"{name}: {must!r} missing"


def test_describe_dataset_carries_the_grammar_and_what_each_period_covers(bearer):
    schema = _call(bearer, "describe_dataset", {"key": KEY})
    assert schema["value_grammar"] == FILTER_GRAMMAR_DOC
    periods = {p["key"]: p for p in next(f for f in schema["filters"] if f["name"] == "timestamp")["periods"]}
    from apps.datasets.dateranges import site_today

    today = site_today()
    # last_7 is 7 days with today; ">= today-7d" would be 8 (T3-10).
    assert periods["last_7"]["to"] == today.isoformat()
    assert (date.fromisoformat(periods["last_7"]["to"]) - date.fromisoformat(periods["last_7"]["from"])).days == 6
    assert "today-6d" in periods["last_7"]["description"] and "8 days" in periods["last_7"]["description"]
    assert "whole of last month" in periods["pmtd"]["description"]


def test_query_tool_describes_each_lookup_by_its_columns_type(bearer):
    tools = {t["name"]: t for t in _rpc(bearer, "tools/list")["result"]["tools"]}
    props = tools[f"query_dataset_{KEY}"]["inputSchema"]["properties"]
    # G1-6: a number and a time of day don't get the date text; a time says HH:MM.
    assert "relative day" not in props["response_time_ms__gte"]["description"]
    assert "HH:MM" in props["at_time__gte"]["description"] and "relative" not in props["at_time__gte"]["description"]
    assert "today-30d" in props["timestamp__lt"]["description"]
    # The bare date arg lists what it takes (V1-7: not only the presets) and points at the lookups.
    bare = props["timestamp"]["description"]
    assert "yesterday" in bare and "today-3d" in bare and "mtd" in bare and "timestamp__gte" in bare


# -- T3-2: a bad date in a tree teaches the forms --------------------------------------------------


def test_a_bad_date_in_a_filter_tree_names_the_relative_forms(bearer):
    out = _call(
        bearer,
        "metric_preview",
        {"dataset": KEY, "filter_tree": {"field": "timestamp", "op": "<", "value": "today-30x"}},
    )
    problems = " ".join(out["problems"]) if isinstance(out.get("problems"), list) else json.dumps(out)
    assert "today-30d" in problems and "2026-01-31T14:00" in problems


# -- T3-5, G3-2, T2-11: the reading is faithful ---------------------------------------------------


def test_a_midnight_keeps_its_time_in_the_reading(bearer):
    def summary(value2: str) -> str:
        tree = {"field": "timestamp", "op": "between", "value": "2026-11-16T12:00", "value2": value2}
        return _call(bearer, "metric_preview", {"dataset": KEY, "filter_tree": tree})["result"]["summary"]

    assert summary("2026-11-17T00:00").endswith("and 2026-11-17 00:00")
    assert summary("2026-11-17").endswith("and 2026-11-17")


def test_the_query_tool_takes_a_relative_day_over_mcp(bearer):
    # Over /mcp, where test settings also check the result against the
    # query tool's outputSchema (a time-annotated column among the cells).
    _row(timezone.now() - timedelta(days=40), path="/old")
    _row(timezone.now(), path="/new")
    out = _call(bearer, f"query_dataset_{KEY}", {"timestamp__gte": "today-30d"})
    assert out["mode"] == "rows" and [r["path"] for r in out["results"]] == ["/new"]


@pytest.mark.parametrize(
    "op,value,words",
    [
        ("<", "today-30d", "more than 30 days ago"),
        (">", "today-1d", "less than 1 day ago"),
        ("<=", "today-1y", "1 year ago or earlier"),
        (">=", "today-7d", "7 days ago or later"),
        ("<=", "today+2w", "2 weeks from now or earlier"),
        ("=", "today+1d", "= 1 day from now"),
        ("<", "today", "before today"),
    ],
)
def test_a_relative_day_reads_in_words_that_cant_be_inverted(op, value, words):
    assert describe_filter_tree({"field": "created", "op": op, "value": value}, {"created": "Created"}) == (
        f"Created {words}"
    )


def test_a_choice_reads_as_its_label(bearer):
    from apps.dashboards.models import Metric

    m = Metric.objects.create(
        key="g_choice",
        name="G",
        dataset=KEY,
        agg="count",
        filter_tree={"field": "method", "op": "in", "value": ["GET", "POST"]},
    )
    # No choices on RequestLog.method: values read as they are.
    assert m.filter_summary.endswith("in GET, POST")
    assert (
        describe_filter_tree(
            {"field": "priority", "op": "in", "value": ["high", "low"]},
            {"priority": "Priority"},
            {"priority": {"high": "High", "low": "Low"}},
        )
        == "Priority in High, Low"
    )


#: Trees over one dataset's columns. Every pair that reads the same must compile
#: to the same condition: a reading is what a person checks a card by.
_COLUMNS = {"at": "datetime", "day": "date", "n": "integer", "t": "time", "s": "string"}
_CASES: list[dict] = [
    {"field": "at", "op": ">", "value": "2026-01-31"},
    {"field": "at", "op": ">", "value": "2026-01-31T00:00"},
    {"field": "at", "op": ">", "value": "2026-01-31T00:00:00"},
    {"field": "at", "op": "=", "value": "2026-01-31"},
    {"field": "at", "op": "=", "value": "2026-01-31T00:00"},
    {"field": "at", "op": "between", "value": "2026-01-01", "value2": "2026-01-31"},
    {"field": "at", "op": "between", "value": "2026-01-01T00:00", "value2": "2026-01-31T00:00"},
    {"field": "at", "op": "between", "value": "2026-01-01", "value2": "2026-01-31T00:00"},
    {"field": "at", "op": "<", "value": "today-30d"},
    {"field": "at", "op": "<=", "value": "today-30d"},
    {"field": "at", "op": ">", "value": "today-30d"},
    {"field": "at", "op": ">=", "value": "today-30d"},
    {"field": "at", "op": ">=", "value": "today-1m"},
    {"field": "at", "op": ">=", "value": "today-4w"},
    {"field": "at", "op": ">=", "value": "today-28d"},
    {"field": "at", "op": "<", "value": "today"},
    {"field": "at", "op": "<", "value": "today-0d"},
    {"field": "at", "op": "<", "value": "2026-01-31T14:05"},
    {"field": "at", "op": "<", "value": "2026-01-31T14:05:30"},
    {"field": "at", "op": "gte", "value": "today+2w"},
    {"field": "at", "op": "after", "value": "today+2w"},
    {"field": "day", "op": "<=", "value": "today-7d"},
    {"field": "day", "op": "<", "value": "today-7d"},
    {"field": "n", "op": ">", "value": 30},
    {"field": "n", "op": ">", "value": "30"},
    {"field": "n", "op": "between", "value": 1, "value2": 5},
    {"field": "t", "op": ">=", "value": "09:00"},
    {"field": "t", "op": ">", "value": "09:00"},
    {"field": "s", "op": "isnull", "value": True},
    {"field": "s", "op": "isnull", "value": False},
    {"field": "s", "op": "=", "value": "a b"},
    {"field": "s", "op": "=", "value": "2026-01-31T00:00"},
    {"field": "s", "op": "!=", "value": "x"},
    {"field": "s", "op": "in", "value": ["x", "y"]},
    {"and": [{"field": "n", "op": ">", "value": 1}, {"field": "s", "op": "=", "value": "x"}]},
    {"or": [{"field": "n", "op": ">", "value": 1}, {"field": "s", "op": "=", "value": "x"}]},
]


def test_two_trees_that_read_the_same_compile_to_the_same_condition():
    today = date(2026, 3, 31)
    by_reading: dict[str, list[tuple[dict, Any]]] = {}
    for tree in _CASES:
        q = compile_filter_tree(tree, columns=_COLUMNS, filterable=set(_COLUMNS), today=today, text_columns={"s"})
        by_reading.setdefault(describe_filter_tree(tree), []).append((tree, q))
    for reading, group in by_reading.items():
        first_tree, first_q = group[0]
        for tree, q in group[1:]:
            assert q == first_q, f"{reading!r}: {first_tree} and {tree} read the same but differ"
    # And the readings the evaluation caught are now different.
    assert describe_filter_tree(_CASES[0]) != describe_filter_tree(_CASES[1])
    assert describe_filter_tree(_CASES[5]) != describe_filter_tree(_CASES[6])


# -- G3-3: one time zone for "today" and a day, whoever reads it ----------------------------------


def test_a_stored_day_counts_the_same_for_a_session_in_another_zone_and_a_token(admin, bearer, settings):
    settings.TIME_ZONE = "America/New_York"
    admin.profile.timezone = "Asia/Tokyo"
    admin.profile.save()
    # 03:00 UTC on Jan 31 is Jan 30 in New York and Jan 31 in Tokyo.
    _row(datetime(2026, 1, 31, 3, 0, tzinfo=dt_timezone.utc))
    _row(datetime(2026, 1, 31, 16, 0, tzinfo=dt_timezone.utc))  # Jan 31 in both
    tree = json.dumps({"field": "timestamp", "op": "=", "value": "2026-01-31"})
    url = reverse("datasets:scalar", args=[KEY])

    session = Client()
    session.force_login(admin)
    by_session = session.get(url, {"filter_tree": tree}).json()
    by_token = Client().get(url, {"filter_tree": tree}, HTTP_AUTHORIZATION=bearer).json()
    flat_session = session.get(url, {"timestamp__lte": "2026-01-30"}).json()
    flat_token = Client().get(url, {"timestamp__lte": "2026-01-30"}, HTTP_AUTHORIZATION=bearer).json()
    assert by_session["value"] == by_token["value"] == 1  # the site's Jan 31: only the 16:00 row
    assert flat_session["value"] == flat_token["value"] == 1


def test_today_is_the_sites_today_not_the_viewers(settings, monkeypatch):
    from apps.datasets.filter_tree import relative_day

    settings.TIME_ZONE = "America/New_York"
    moment = datetime(2026, 1, 31, 3, 0, tzinfo=dt_timezone.utc)  # Jan 30 in New York, Jan 31 in Tokyo
    monkeypatch.setattr(timezone, "now", lambda: moment)
    with timezone.override("Asia/Tokyo"):
        assert relative_day("today") == date(2026, 1, 30)
        assert relative_day("today-1d") == date(2026, 1, 29)


# -- V1-6: chart buckets, the bare "today" preset and goal captures use the site's zone too ---------


def _tokyo_session(admin) -> Client:
    admin.profile.timezone = "Asia/Tokyo"
    admin.profile.save()
    session = Client()
    session.force_login(admin)
    return session


def test_a_trend_buckets_by_the_sites_days_for_every_reader(admin, bearer, settings):
    from apps.dashboards.models import Metric

    settings.TIME_ZONE = "America/New_York"
    session = _tokyo_session(admin)
    _row(datetime(2026, 1, 31, 3, 0, tzinfo=dt_timezone.utc))  # Jan 30 in New York
    _row(datetime(2026, 1, 31, 16, 0, tzinfo=dt_timezone.utc))  # Jan 31 everywhere
    # Only the seeded rows: each request here logs a RequestLog row of its own.
    Metric.objects.create(
        key="g_trend",
        name="T",
        dataset=KEY,
        agg="count",
        period_field="timestamp",
        filter_tree={"field": "path", "op": "=", "value": "/g"},
    )
    url = "/smallstack/dashboards/api/metrics/g_trend/trend/"

    def days(client: Client, **extra: str) -> dict[str, Any]:
        body = client.get(url, {"grain": "day"}, **extra).json()
        return {p["label"]: p["value"] for p in body["points"] if p["value"]}

    by_session, by_token = days(session), days(Client(), HTTP_AUTHORIZATION=bearer)
    assert by_session == by_token
    assert by_token.get("Jan 30, 2026") == 1 and by_token.get("Jan 31, 2026") == 1


def test_the_bare_today_preset_is_the_sites_today(admin, bearer, settings, monkeypatch):
    settings.TIME_ZONE = "America/New_York"
    session = _tokyo_session(admin)
    _row(datetime(2026, 1, 31, 3, 0, tzinfo=dt_timezone.utc))  # Jan 30 in New York, Jan 31 in Tokyo
    _row(datetime(2026, 1, 31, 16, 0, tzinfo=dt_timezone.utc))  # Jan 31 in both
    moment = datetime(2026, 1, 31, 4, 0, tzinfo=dt_timezone.utc)  # still Jan 30 in New York
    monkeypatch.setattr(timezone, "now", lambda: moment)
    url = reverse("datasets:scalar", args=[KEY])
    query = {"timestamp": "today", "path": "/g"}  # each request logs a row of its own
    by_session = session.get(url, query).json()["value"]
    by_token = Client().get(url, query, HTTP_AUTHORIZATION=bearer).json()["value"]
    assert by_session == by_token == 1


def test_a_goal_capture_period_is_the_sites_day_whoever_takes_it(settings, monkeypatch):
    from apps.dashboards.snapshots import DAILY, current_period

    settings.TIME_ZONE = "America/New_York"
    moment = datetime(2026, 12, 6, 2, 55, tzinfo=dt_timezone.utc)  # Dec 5, 21:55 in New York; Dec 6 in Tokyo
    monkeypatch.setattr(timezone, "now", lambda: moment)
    with timezone.override("Asia/Tokyo"):  # what a Tokyo viewer's session activates
        period = current_period(DAILY)
    assert period.start.isoformat() == "2026-12-05T00:00:00-05:00"
    assert period.label == "Dec 5, 2026"


# -- W1-6: a hand-entered value's "not in the future" is the site's day ------------------------------


def test_a_manual_entry_for_the_sites_tomorrow_is_refused_on_every_road(admin, bearer, settings, monkeypatch):
    from apps.dashboards.models import Metric, MetricEntry

    settings.TIME_ZONE = "America/New_York"
    session = _tokyo_session(admin)
    metric = Metric.objects.create(key="g_manual", name="M", source="manual", agg="latest")
    moment = datetime(2026, 12, 6, 4, 44, tzinfo=dt_timezone.utc)  # Dec 5, 23:44 in New York; Dec 6 in Tokyo
    monkeypatch.setattr(timezone, "now", lambda: moment)

    session.post(f"/smallstack/dashboards/m/{metric.key}/entries/", {"date": "2026-12-06", "value": "5"})
    by_token = _call(bearer, "metric_record_value", {"key": metric.key, "date": "2026-12-06", "value": 5})
    assert not MetricEntry.objects.filter(metric=metric).exists()
    assert "hasn't happened yet" in json.dumps(by_token)
    # The site's today is fine on both roads.
    session.post(f"/smallstack/dashboards/m/{metric.key}/entries/", {"date": "2026-12-05", "value": "5"})
    assert MetricEntry.objects.filter(metric=metric, date=date(2026, 12, 5)).exists()
    page = session.get(metric.get_absolute_url()).content.decode()
    assert 'max="2026-12-05"' in page
