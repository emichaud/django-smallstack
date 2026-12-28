"""A fractional grid position is refused as not a whole number (REF26).

``x: 1.5`` was told "the cell must fit in 12 columns" by the layout check (it
fits), and ``dashboard_add_card`` / the REST cells route took it as ``int(1.5)``,
so 1, without a word. Each surface now says the value must be a whole number,
and nothing is saved.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

CARD = {"id": "k1", "type": "metric", "dataset": "smallstack_users", "agg": "count", "title": "Users"}


@pytest.fixture
def rest():
    admin = get_user_model().objects.create_superuser("frac-admin", "frac@example.com", "pw")
    return Client(headers={"authorization": f"Bearer {APIToken.create_token(user=admin, name='frac')[1]}"})


@pytest.fixture
def board(rest):
    resp = rest.post(
        "/smallstack/api/dashboards/boards/",
        json.dumps({"name": "Frac", "visibility": "personal"}),
        content_type="application/json",
    )
    assert resp.status_code == 201, resp.content
    return resp.json()["slug"]


def _said(body) -> str:
    return json.dumps(body)


def test_crud_layout_with_a_fractional_x_says_whole_number(rest, board):
    pk = Dashboard.objects.get(slug=board).pk
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{pk}/",
        json.dumps({"layout": [{**CARD, "x": 1.5, "y": 0, "w": 3, "h": 2}]}),
        "application/json",
    )
    assert resp.status_code == 400
    assert "x: a whole number, not 1.5" in _said(resp.json())
    assert "fit in 12 columns" not in _said(resp.json())
    assert Dashboard.objects.get(slug=board).layout == []


def test_a_whole_float_is_a_whole_number(rest, board):
    pk = Dashboard.objects.get(slug=board).pk
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{pk}/",
        json.dumps({"layout": [{**CARD, "x": 2.0, "y": 0, "w": 3, "h": 2}]}),
        "application/json",
    )
    assert resp.status_code == 200, resp.json()
    assert Dashboard.objects.get(slug=board).cell("k1")["x"] == 2


def test_rest_cells_route_refuses_a_fraction_instead_of_flooring_it(rest, board):
    resp = rest.post(
        f"/smallstack/dashboards/api/boards/{board}/cells/", json.dumps({**CARD, "x": 1.5}), "application/json"
    )
    assert resp.status_code == 400
    assert "x must be a whole number, not 1.5" in _said(resp.json())
    assert Dashboard.objects.get(slug=board).layout == []


def test_mcp_add_card_refuses_a_fraction(rest, board):
    args = {**CARD, "dashboard": board, "w": 2.5}
    params = {"name": "dashboard_add_card", "arguments": args}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
    assert out["result"]["isError"] is True
    # The dispatcher holds the argument to its declared type before the tool runs.
    assert "w: expected integer, got number" in out["result"]["content"][0]["text"]
    assert Dashboard.objects.get(slug=board).layout == []
