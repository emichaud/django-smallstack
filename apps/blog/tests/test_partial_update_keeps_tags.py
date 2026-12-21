"""G5-1: a partial update that doesn't send ``tag_names`` leaves the post's tags
alone. Driven as an agent does: MCP update_blog_post and REST PATCH."""

from __future__ import annotations

import pytest

from apps.blog.models import Post
from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db


def _tags(pk):
    return sorted(Post.objects.get(pk=pk).tags.values_list("name", flat=True))


def test_an_update_without_tag_names_keeps_the_tags(owner, blog):
    agent = Agent(owner)
    post = agent.tool("create_blog_post", {"blog": blog.pk, "title": "g5 tp", "tag_names": "alpha, beta"})
    assert _tags(post["id"]) == ["alpha", "beta"]
    agent.tool("update_blog_post", {"id": post["id"], "excerpt": "only"})
    assert _tags(post["id"]) == ["alpha", "beta"]
    resp = agent.rest("PATCH", f"/smallstack/api/blog/posts/{post['id']}/", {"excerpt": "rest only"})
    assert resp.status_code == 200, resp.content
    assert _tags(post["id"]) == ["alpha", "beta"]
    agent.tool("update_blog_post", {"id": post["id"], "tag_names": "alpha"})  # sent: applied
    assert _tags(post["id"]) == ["alpha"]
    agent.tool("update_blog_post", {"id": post["id"], "tag_names": ""})  # sent empty: cleared
    assert _tags(post["id"]) == []
