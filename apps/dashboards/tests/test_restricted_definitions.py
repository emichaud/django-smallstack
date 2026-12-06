"""A card its viewer can't read shows no definition through the API (V3-3).

The page drew such a card as "restricted" with its title, but the snapshot,
get_dashboard and the list rows handed the same viewer the card's filter values.
Now each gives placement, type, title and source name plus ``restricted``."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
SECRET = {"field": "path", "op": "contains", "value": "boardroom-SECRET"}


def _clients(user):
    raw = APIToken.create_token(user=user, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})

    def call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
        return json.loads(out["result"]["content"][0]["text"])

    return rest, call


@pytest.fixture
def board():
    admin = User.objects.create_user("rd-admin", password="x", is_staff=True)
    d = Dashboard(
        name="Shared",
        slug="rd-shared",
        owner=admin,
        layout=[
            {
                "id": "s",
                "type": "metric",
                "title": "Odd paths",
                "dataset": "smallstack_requests",  # staff-only data
                "filter_tree": SECRET,
                "agg": "count",
                "period_field": "timestamp",
                "x": 0,
                "y": 0,
                "w": 3,
                "h": 2,
            },
            {"id": "n", "type": "text", "options": {"markdown": "public note"}, "x": 3, "y": 0, "w": 3, "h": 2},
        ],
    )
    d.save()
    d.shared_with_everyone = True
    d.save()
    return admin


def test_a_member_sees_no_filter_values_anywhere(board):
    member = User.objects.create_user("rd-alice", password="x")
    rest, call = _clients(member)
    reads = {
        "snapshot": call("dashboard_snapshot", dashboard="rd-shared"),
        "values": rest.get("/smallstack/dashboards/api/boards/rd-shared/values/").json(),
        "cell": rest.get("/smallstack/dashboards/api/boards/rd-shared/cells/s/").json(),
        "get_dashboard": call("get_dashboard", slug="rd-shared"),
        "list_dashboards": call("list_dashboards"),
        "rest_list": rest.get("/smallstack/api/dashboards/boards/").json(),
    }
    for name, body in reads.items():
        text = json.dumps(body)
        assert "rd-shared" in text or name == "cell", name
        assert "SECRET" not in text, name
        assert "public note" in text or name == "cell", name  # what they may read is still there
    cell = next(c for c in reads["snapshot"]["cells"] if c["id"] == "s")
    assert cell["restricted"] is True and cell["title"] == "Odd paths" and "filter_tree" not in cell
    layout_cell = next(c for c in reads["get_dashboard"]["layout"] if c["id"] == "s")
    assert layout_cell == {**{k: layout_cell[k] for k in layout_cell}, "restricted": True}


def test_the_owner_still_reads_the_whole_definition_and_it_is_stored_intact(board):
    rest, call = _clients(board)
    assert "SECRET" in json.dumps(call("get_dashboard", slug="rd-shared"))
    assert "SECRET" in json.dumps(call("dashboard_snapshot", dashboard="rd-shared"))
    assert Dashboard.objects.get(slug="rd-shared").layout[0]["filter_tree"] == SECRET
