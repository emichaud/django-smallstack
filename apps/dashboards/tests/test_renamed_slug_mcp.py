"""D4-3 (evaluation 56): over MCP, a renamed slug's not-found names the current slug.

The pages and REST redirect an old slug (REF26); MCP tools answered "no
dashboard 'old' — use list_dashboards", so an agent holding an old slug had to
go looking. Now the not-found names the new slug — to a caller who may open
the row. To anyone else it is word for word the not-found of a key that never
existed, so the new slug isn't told to them.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.models import Dashboard, GoalList, Playlist, Report
from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture
def owner():
    return User.objects.create_user("mcp-rn-owner", password="pw", is_staff=True)


@pytest.fixture
def stranger():
    return User.objects.create_user("mcp-rn-stranger", password="pw")


def _renamed(model, owner, **extra):
    row = model.objects.create(name="Renamed", slug="old-slug", owner=owner, **extra)
    row.slug = "new-slug"
    row.save()
    return row


#: (model, tool, the argument that carries the slug)
CALLS = [
    (Dashboard, "get_dashboard", "slug"),
    (Dashboard, "update_dashboard", "slug"),
    (Dashboard, "delete_dashboard", "slug"),
    (Dashboard, "dashboard_snapshot", "dashboard"),
    (Report, "report_values", "report"),
    (Report, "get_report", "slug"),
    (GoalList, "goal_list_values", "goal_list"),
    (GoalList, "goal_list_add_goal", "goal_list"),
    (GoalList, "get_goal_list", "slug"),
    (Playlist, "playlist_slides", "playlist"),
    (Playlist, "get_playlist", "slug"),
]


@pytest.mark.parametrize("model, tool, arg", CALLS, ids=[c[1] for c in CALLS])
def test_the_not_found_names_the_new_slug_to_whoever_may_open_it(owner, stranger, model, tool, arg):
    row = _renamed(model, owner)
    extra = {"name": "x"} if tool.startswith("update_") else {}

    error = Agent(owner).tool_refusal(tool, {arg: "old-slug", **extra})
    assert error["code"] == "not_found"
    assert "'new-slug'" in error["message"], error
    assert model.objects.get(pk=row.pk).slug == "new-slug", "nothing was written"

    hidden = Agent(stranger).tool_refusal(tool, {arg: "old-slug", **extra})
    missing = Agent(stranger).tool_refusal(tool, {arg: "never-was", **extra})
    assert hidden["code"] == missing["code"] == "not_found"
    assert "new-slug" not in str(hidden)
    assert hidden["message"] == missing["message"].replace("never-was", "old-slug")


def test_the_named_slug_works(owner):
    _renamed(Dashboard, owner)
    agent = Agent(owner)
    error = agent.tool_refusal("get_dashboard", {"slug": "old-slug"})
    assert "call again with slug='new-slug'" in error["message"]
    assert agent.tool("get_dashboard", {"slug": "new-slug"})["slug"] == "new-slug"
