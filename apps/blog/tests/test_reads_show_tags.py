"""G6-2 (minors-notes C2-3): a post's tags are in its read, REST and MCP, in the
shape ``tag_names`` takes, so an agent can add one tag without dropping the
others. Driven as an agent does: REST GET, MCP get_blog_post / list_blog_posts."""

from __future__ import annotations

import pytest

from apps.blog.models import Post
from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db


def test_rest_and_mcp_reads_carry_the_tags(owner, blog):
    agent = Agent(owner)
    post = agent.tool("create_blog_post", {"blog": blog.pk, "title": "c23 tags", "tag_names": "beta, alpha"})
    resp = agent.rest("GET", f"/smallstack/api/blog/posts/{post['id']}/")
    assert resp.status_code == 200, resp.content
    assert resp.json()["tag_names"] == "alpha, beta"
    got = agent.tool("get_blog_post", {"id": post["id"]})
    assert got["tag_names"] == "alpha, beta"
    listed = agent.tool("list_blog_posts", {"blog": str(blog.pk)})
    assert [r["tag_names"] for r in listed["results"] if r["id"] == post["id"]] == ["alpha, beta"]
    rows = agent.rest("GET", f"/smallstack/api/blog/posts/?blog={blog.pk}").json()["results"]
    assert [r["tag_names"] for r in rows if r["id"] == post["id"]] == ["alpha, beta"]


def test_read_add_one_write_back_keeps_the_others(owner, blog):
    agent = Agent(owner)
    post = agent.tool("create_blog_post", {"blog": blog.pk, "title": "c23 add", "tag_names": "alpha, beta"})
    read = agent.tool("get_blog_post", {"id": post["id"]})
    agent.tool("update_blog_post", {"id": post["id"], "tag_names": read["tag_names"] + ", gamma"})
    assert sorted(Post.objects.get(pk=post["id"]).tags.values_list("name", flat=True)) == ["alpha", "beta", "gamma"]


def test_an_untagged_post_reads_empty(owner, blog):
    agent = Agent(owner)
    post = agent.tool("create_blog_post", {"blog": blog.pk, "title": "c23 none"})
    assert agent.tool("get_blog_post", {"id": post["id"]})["tag_names"] == ""
