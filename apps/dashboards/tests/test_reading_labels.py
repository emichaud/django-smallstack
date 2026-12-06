"""A reading says a related row's name and a choice's label, never the stored
value (T2-11, V2-13): the metric preview over MCP-shaped args, the browse page's
"Also applied" chips, and the Make-a-metric modal."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.activity.models import RequestLog
from apps.dashboards.models import Metric
from apps.dashboards.previews import preview_metric
from apps.datasets.registry import dataset

User = get_user_model()
pytestmark = pytest.mark.django_db


@dataset("t_reading_log", label="Reading log", columns=["path", "user"], filterable=["path", "user"])
def _log(request=None):
    return RequestLog.objects.all()


@dataset("t_reading_metrics", label="Reading metrics", columns=["key", "source", "agg"], filterable=["key", "source"])
def _metrics(request=None):
    return Metric.objects.all()


@pytest.fixture
def staff(client):
    user = User.objects.create_user(username="reader", password="pw-123456", is_staff=True, is_superuser=True)
    client.force_login(user)
    return user


def test_a_related_row_reads_as_its_name(staff):
    other = User.objects.create_user(username="harbor", password="x")
    out = preview_metric(
        staff,
        {"dataset": "t_reading_log", "agg": "count", "filter_tree": {"field": "user", "op": "in", "value": [other.pk]}},
    )
    assert out["result"]["summary"].endswith("in harbor"), out["result"]["summary"]
    metric = Metric.objects.create(
        key="r_user",
        name="R",
        dataset="t_reading_log",
        agg="count",
        filter_tree={"field": "user", "op": "=", "value": other.pk},
    )
    assert metric.filter_summary.endswith("= harbor")


def test_the_also_applied_chip_reads_the_choice_label(client, staff):
    html = client.get(reverse("datasets:browse", args=["t_reading_metrics"]), {"source__ne": "manual"}).content.decode()
    assert "ds-extra-chip" in html
    assert "“Entered by hand”" in html and "≠ manual" not in html


def test_the_make_a_metric_reading_reads_the_choice_label(client, staff):
    tree = {"field": "source", "op": "=", "value": "rate"}
    resp = client.get(
        reverse("dashboards_metric_quick"),
        {"dataset": "t_reading_metrics", "filter_tree": json.dumps(tree), "agg": "count"},
        HTTP_HX_REQUEST="true",
    )
    html = resp.content.decode()
    assert "where Source = “A rate”" in html, html[:2000]
