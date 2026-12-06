"""Round 3 of Test Lab evaluation 49.

X1-9: a leaf missing what its operator needs says so in that operator's words
(a ``between`` without ``value2`` was told "a value is required (to match empty
values use op 'isnull' …)"). T3-9: the shipped datasets' free-text columns (a log
message, a run's message, an event's title and notes, an approval's title, an
error) are filterable as a "contains…" box with is-empty, and are never probed for
a dropdown of their values. Driven over REST (Bearer) and MCP (``/mcp``).
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.datasets.core import get_dataset
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def staff():
    return User.objects.create_user("r3-staff", password="x", is_staff=True, is_superuser=True)


@pytest.fixture
def token(staff):
    _obj, raw = APIToken.create_token(user=staff, name="r3", access_level="staff")
    return raw


@pytest.fixture
def rest(token):
    return Client(headers={"authorization": f"Bearer {token}"})


@pytest.fixture
def rpc(token):
    client = Client(headers={"authorization": f"Bearer {token}"})

    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        data = client.post("/mcp", json.dumps(body), content_type="application/json").json()
        assert "result" in data, data
        return json.loads(data["result"]["content"][0]["text"])

    return _call


# -- X1-9: each operator's own missing-value message ---------------------------

DS = "smallstack_requests"
MISSING = [
    ({"field": "timestamp", "op": "between", "value": "2026-01-01"}, "filter.value2: between needs a second value"),
    ({"field": "timestamp", "op": "between", "value": "2026-01-01", "value2": ""}, "between needs a second value"),
    ({"field": "status_code", "op": "between", "value2": 5}, "between needs a first value"),
    ({"field": "status_code", "op": "in", "value": []}, "'in' needs a non-empty list"),
    ({"field": "path", "op": "in", "value": ["/a", ""]}, "'in' has a blank value"),
    ({"field": "path", "op": "contains", "value": ""}, "contains needs the text to look for"),
    ({"field": "timestamp", "op": "period"}, "period needs a period key"),
    ({"field": "status_code", "op": ">", "value": ""}, "'>' needs a value to compare with"),
    ({"field": "timestamp", "op": "<=", "value": None}, "'<=' needs a value to compare with"),
    ({"field": "path", "op": "=", "value": ""}, "a value is required (to match empty values use op 'isnull'"),
]


@pytest.mark.parametrize("leaf, says", MISSING)
def test_a_missing_value_is_said_in_the_operators_words_over_rest(rest, leaf, says):
    resp = rest.get(reverse("datasets:scalar", args=[DS]), {"filter_tree": json.dumps(leaf)})
    assert resp.status_code == 400 and says in resp.json()["error"], resp.content
    if leaf["op"] != "=":
        assert "a value is required" not in resp.json()["error"]


@pytest.mark.parametrize("leaf, says", MISSING)
def test_a_missing_value_is_said_in_the_operators_words_over_mcp(rpc, leaf, says):
    out = rpc("metric_preview", dataset=DS, filter_tree=leaf)
    text = " ".join(out["problems"]) if isinstance(out.get("problems"), list) else json.dumps(out)
    assert says in text, out


# -- T3-9: free-text columns of the shipped datasets ---------------------------

OPENED = [
    ("smallstack_log_records", "message"),
    ("smallstack_log_capture_windows", "note"),
    ("smallstack_scheduled_job_runs", "message"),
    ("smallstack_events", "title"),
    ("smallstack_events", "location"),
    ("smallstack_events", "description"),
    ("smallstack_approval_requests", "title"),
    ("smallstack_heartbeats", "note"),
    ("smallstack_maintenance_windows", "title"),
    ("smallstack_webhook_deliveries", "error"),
    ("smallstack_webhook_receipts", "error"),
    ("smallstack_blog_deliveries", "last_error"),
    ("smallstack_metric_entries", "note"),
]


@pytest.mark.parametrize("key, column", OPENED)
def test_a_free_text_column_is_a_text_box_that_is_never_probed(rest, key, column):
    from apps.dashboards.datasets import MANUAL_DATASET

    key = MANUAL_DATASET if key == "smallstack_metric_entries" else key
    ds = get_dataset(key)
    assert ds is not None, key
    with CaptureQueriesContext(connection) as queries:
        widget = next(f for f in ds.schema()["filters"] if f["name"] == column)
    assert widget["type"] == "text" and "choices" not in widget
    assert {"icontains", "ne"} <= set(widget["lookups"]) and "contains" in widget["ops"] and "isnull" in widget["ops"]
    probes = [
        q["sql"] for q in queries.captured_queries if "DISTINCT" in q["sql"].upper() and f'"{column}"' in q["sql"]
    ]
    assert not probes, probes
    if ds.dfn.enable_api:
        assert rest.get(reverse("datasets:scalar", args=[key]), {column: "x"}).status_code == 200


def _log(message):
    from apps.telemetry.models import LogRecord

    return LogRecord.objects.create(ts=timezone.now(), level="INFO", level_no=20, logger="apps.r3", message=message)


def test_log_messages_filter_by_contains_and_empty_on_every_road(rest, staff):
    for message in ("Disk almost FULL on /var", "disk full again", "all quiet", ""):
        _log(message)
    url = reverse("datasets:scalar", args=["smallstack_log_records"])
    own = {"logger": "apps.r3"}
    assert rest.get(url, {**own, "message": "disk full"}).json()["value"] == 1
    assert rest.get(url, {**own, "message__icontains": "full"}).json()["value"] == 2
    assert rest.get(url, {**own, "message": "__empty__"}).json()["value"] == 1
    tree = {"and": [{"field": "logger", "op": "=", "value": "apps.r3"}, {"field": "message", "op": "isnull"}]}
    assert rest.get(url, {"filter_tree": json.dumps(tree)}).json()["value"] == 1
    tree = {
        "and": [
            {"field": "logger", "op": "=", "value": "apps.r3"},
            {"field": "message", "op": "contains", "value": "DISK"},
        ]
    }
    assert rest.get(url, {"filter_tree": json.dumps(tree)}).json()["value"] == 2
    # The browse page's box and Make a metric: contains, as the box says.
    browser = Client()
    browser.force_login(staff)
    resp = browser.get(reverse("datasets:browse", args=["smallstack_log_records"]), {**own, "message": "full"})
    assert resp.context["page_obj"].paginator.count == 2
    assert 'name="message"' in resp.content.decode() and "contains…" in resp.content.decode()
    from urllib.parse import parse_qs, urlparse

    kept = json.loads(parse_qs(urlparse(resp.context["metric_url"]).query)["filter_tree"][0])
    assert {"field": "message", "op": "contains", "value": "full"} in kept["and"]


def test_event_notes_filter_without_being_shown(rest, staff):
    from apps.calendar.models import Event

    today = timezone.localdate()
    Event.objects.create(title="Patch night", description="Reboot the CORE switch", start_date=today, created_by=staff)
    Event.objects.create(title="Lunch", description="", start_date=today + timedelta(days=1), created_by=staff)
    url = reverse("datasets:rows", args=["smallstack_events"])
    data = rest.get(url, {"description": "core switch"}).json()
    assert data["total"] == 1 and data["results"][0]["title"] == "Patch night"
    assert "description" not in data["results"][0]  # filterable, not displayed
    assert rest.get(url, {"title": "patch"}).json()["total"] == 1
    assert rest.get(url, {"description": "__empty__"}).json()["total"] == 1
