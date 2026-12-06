"""A hand-entered metric asked to roll up with an aggregation it can't take
(OPS51): ``agg: "count"`` used to be saved as ``latest`` without a word. Now it
is refused with the ones it takes; left out, it is still ``latest``. Driven
through the MCP dispatch and the REST CRUD, as an agent meets it."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Metric
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def token():
    staff = User.objects.create_user("agg-staff", password="x", is_staff=True)
    _obj, raw = APIToken.create_token(user=staff, name="agg", access_level="staff")
    return raw


@pytest.fixture
def call(token):
    client = Client(headers={"authorization": f"Bearer {token}"})

    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = client.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return _call


@pytest.fixture
def rest(token):
    return Client(headers={"authorization": f"Bearer {token}"})


def test_mcp_count_on_a_manual_metric_is_refused_naming_the_allowed(call):
    is_error, out = call("create_metric", key="ops51_count", name="Count", source="manual", agg="count")
    assert is_error is True
    text = json.dumps(out)
    assert "latest" in text and "sum" in text and "count" in text
    assert not Metric.objects.filter(key="ops51_count").exists()


def test_mcp_manual_metric_without_agg_is_latest_and_sum_is_kept(call):
    assert call("create_metric", key="ops51_plain", name="Plain", source="manual")[0] is False
    assert Metric.objects.get(key="ops51_plain").agg == "latest"
    assert call("create_metric", key="ops51_sum", name="Sum", source="manual", agg="sum")[0] is False
    assert Metric.objects.get(key="ops51_sum").agg == "sum"


def test_a_dataset_metric_without_agg_is_still_a_count(call):
    is_error, out = call("create_metric", key="ops51_ds", name="Requests", dataset="smallstack_requests")
    assert is_error is False, out
    assert Metric.objects.get(key="ops51_ds").agg == "count"


def test_rest_patch_to_count_is_refused_and_stored_agg_kept(rest, call):
    call("create_metric", key="ops51_patch", name="Patch", source="manual", agg="avg")
    pk = Metric.objects.get(key="ops51_patch").pk
    resp = rest.patch(f"/smallstack/api/dashboards/metrics/{pk}/", json.dumps({"agg": "count"}), "application/json")
    assert resp.status_code == 400 and "agg" in resp.json()["errors"]
    assert Metric.objects.get(pk=pk).agg == "avg"


def test_rest_switching_a_count_metric_to_manual_still_works(rest, call):
    call("create_metric", key="ops51_switch", name="Switch", dataset="smallstack_requests")
    pk = Metric.objects.get(key="ops51_switch").pk
    resp = rest.patch(f"/smallstack/api/dashboards/metrics/{pk}/", json.dumps({"source": "manual"}), "application/json")
    assert resp.status_code == 200, resp.json()
    assert Metric.objects.get(pk=pk).agg == "latest"


def test_mcp_preview_says_so_too(call):
    _e, out = call("metric_preview", source="manual", agg="count")
    assert out["ok"] is False and any(p.startswith("agg:") and "latest" in p for p in out["problems"]), out
    _e, out = call("metric_preview", source="manual")
    assert not any(p.startswith("agg:") for p in out.get("problems") or [])
