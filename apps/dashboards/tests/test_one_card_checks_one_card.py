"""Answering for one card checks that card, not the whole board.

``board_values(only=…)`` (the per-card REST values and Download data) used to
validate every card on the dashboard, and each chart card's check asked its
dataset's ``schema()``, which counts the values of every filter: a 31-card board
paid ~3 s of server time per card fetch (reported from a downstream project).
Now one card is checked, and a card's fit to its dataset reads columns only.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.dashboards.boards import board_values
from apps.dashboards.models import Dashboard
from apps.datasets.capabilities import capabilities
from apps.datasets.core import get_dataset
from apps.datasets.registry import all_defs

pytestmark = pytest.mark.django_db

PIE = {
    "type": "pie",
    "dataset": "smallstack_requests",
    "agg": "count",
    "options": {"dimension": "method"},
    "w": 3,
    "h": 3,
}


def _board(n: int) -> Dashboard:
    layout = [{**PIE, "id": f"c{i}", "x": (i % 4) * 3, "y": (i // 4) * 3} for i in range(n)]
    board = Dashboard(name=f"B{n}", slug=f"b{n}", layout=layout)
    board.save()
    return board


def _queries_for_one(board: Dashboard, user) -> int:
    request = RequestFactory().get("/")
    request.user = user
    board_values(board, request, None, only="c0")  # warm the per-process caches
    with CaptureQueriesContext(connection) as q:
        [entry] = board_values(board, request, None, only="c0")
    assert entry["id"] == "c0" and "groups" in entry
    return len(q.captured_queries)


def test_one_cards_values_cost_the_same_on_a_big_board():
    user = get_user_model().objects.create_user("oc", password="x", is_staff=True, is_superuser=True)
    assert _queries_for_one(_board(31), user) == _queries_for_one(_board(1), user)


def test_a_card_stored_before_a_rule_tightened_still_says_so_on_its_own():
    board = _board(2)
    Dashboard.objects.filter(pk=board.pk).update(
        layout=[*board.layout[:1], {**board.layout[1], "options": {"dimension": "no_such_column"}}]
    )
    board.refresh_from_db()
    request = RequestFactory().get("/")
    request.user = get_user_model().objects.create_user("oc2", password="x", is_superuser=True, is_staff=True)
    [entry] = board_values(board, request, None, only="c1")
    assert entry.get("problems"), entry
    [fine] = board_values(board, request, None, only="c0")
    assert "problems" not in fine


def test_capabilities_from_columns_match_the_schemas():
    for dfn in all_defs():
        ds = get_dataset(dfn.key)
        if ds is None:
            continue
        try:
            # A savepoint: on Postgres a failed query aborts the transaction, so
            # every later query in the test (a dataset resolver's) would fail too.
            with transaction.atomic():
                expected = capabilities(ds.schema())
        except Exception:  # noqa: BLE001 — a dataset that can't build here (a missing table) isn't the point
            continue
        assert ds.capabilities() == expected, dfn.key


def test_capabilities_read_no_rows():
    ds = get_dataset("smallstack_requests")
    ds.columns()  # its shape, read once per process
    with CaptureQueriesContext(connection) as q:
        ds.capabilities()
    assert len(q.captured_queries) == 0
