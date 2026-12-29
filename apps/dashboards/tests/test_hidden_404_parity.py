"""Another scope's metric, dashboard or report is a 404 word for word the same
as a missing key's, even on the DEBUG page (evaluation 56, G1-2)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings

from apps.activity.models import RequestLog
from apps.dashboards.models import Dashboard, Metric, Report
from apps.datasets import registry
from apps.datasets.registry import DatasetDef
from apps.smallstack import scopes
from apps.smallstack.scopes import set_scope_policy

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture(autouse=True)
def datasets(monkeypatch: pytest.MonkeyPatch) -> None:
    dfn = DatasetDef(key="h_red", fn=lambda: RequestLog.objects.all(), access="auth", scope="red")
    monkeypatch.setitem(registry._dataset_registry, dfn.key, dfn)


@pytest.fixture(autouse=True)
def policy(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(scopes, "_policy", None)
    set_scope_policy(lambda u: None if u.is_superuser else frozenset({u.get_username().split("-")[0]}))
    yield
    set_scope_policy(None)


@pytest.fixture
def rows() -> dict[str, Any]:
    metric = Metric.objects.create(key="hred_m", name="Red metric", dataset="h_red", agg="count")
    board = Dashboard.objects.create(
        slug="hred-b", name="Red board",
        layout=[{"id": "a", "type": "metric", "metric": "hred_m", "x": 0, "y": 0, "w": 3, "h": 2}],
    )
    report = Report.objects.create(slug="hred-r", name="Red report", items=[{"metric": "hred_m"}])
    assert metric.scope == board.scope == report.scope == "red"
    return {"metric": metric, "dashboard": board, "report": report}


@pytest.fixture
def blue() -> Client:
    user = User.objects.create_user("blue-staff", password="x", is_staff=True)
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    return client


def _page(client: Client, url: str) -> str:
    with override_settings(DEBUG=True):
        response = client.get(url)
    assert response.status_code == 404
    return response.content.decode()


def _exception_value(body: str) -> str:
    match = re.search(r'<pre class="exception_value">(.*?)</pre>', body, re.S)
    return match.group(1).strip() if match else ""


ROUTES = [
    ("/smallstack/dashboards/m/{}/", "metric", "key", "nope_m", "Metric"),
    ("/smallstack/dashboards/m/{}/rows/", "metric", "key", "nope_m", "Metric"),
    ("/smallstack/dashboards/d/{}/", "dashboard", "slug", "nope-b", "Dashboard"),
    ("/smallstack/dashboards/r/{}/", "report", "slug", "nope-r", "Report"),
]


@pytest.mark.parametrize("url, kind, field, missing, model", ROUTES)
def test_another_scopes_row_has_the_missing_keys_404(blue, rows, url, kind, field, missing, model):
    hidden = _page(blue, url.format(getattr(rows[kind], field)))
    absent = _page(blue, url.format(missing))
    assert _exception_value(hidden) == _exception_value(absent) == f"No {model} matches the given query."


@pytest.mark.parametrize("action", ["duplicate", "archive", "defaults/reset"])
@pytest.mark.parametrize("kind", ["metric", "dashboard", "report"])
def test_confirmations_by_pk_have_the_missing_keys_404(blue, rows, action, kind):
    model = {"metric": "Metric", "dashboard": "Dashboard", "report": "Report"}[kind]
    hidden = _page(blue, f"/smallstack/dashboards/{action}/{kind}/{rows[kind].pk}/")
    absent = _page(blue, f"/smallstack/dashboards/{action}/{kind}/999999/")
    assert _exception_value(hidden) == _exception_value(absent) == f"No {model} matches the given query."
