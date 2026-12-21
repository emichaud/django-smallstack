"""G1-1: the Studio editor and the blog settings page carry the row version.

The page is opened, an agent saves (update_blog_post / update_blog), then the
person saves the page as loaded with another field changed: the save is
refused with the shared message, the agent's edit stays, and the header still
names the row as stored (G2-3)."""

from __future__ import annotations

import json
import re

import pytest

from apps.blog import mcp_tools  # noqa: F401  (registers the tools)
from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context
from apps.smallstack.tests.test_row_versions import _FormFields, _the_edit_form

pytestmark = pytest.mark.django_db

STUDIO = "/my/blogs"


def _agent(user, tool, args):
    """The agent's write, through the advertised MCP tool."""
    token = set_context(ToolContext(user=user, token=None, request=None))
    try:
        result = TOOL_HANDLERS[tool](args)
    finally:
        reset_context(token)
    assert "error" not in result, json.dumps(result, default=str)


def test_the_editor_doesnt_undo_an_agents_edit(client, owner, blog, draft):
    client.force_login(owner)
    url = f"{STUDIO}/{blog.slug}/posts/{draft.pk}/"
    data = _the_edit_form(client.get(url).content.decode())
    _agent(owner, "update_blog_post", {"id": draft.pk, "body_markdown": "AGENT body"})
    data["title"] = ["Mine"]
    resp = client.post(url, data)
    html = resp.content.decode()
    assert resp.status_code == 200, resp.get("Location")
    assert "Someone saved this since you opened it" in html and 'class="stale-version-reload"' in html
    assert 'role="alert"' in html
    title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
    assert "Unfinished" in title and "Mine" not in title  # the header names the post as stored (G2-3)
    draft.refresh_from_db()
    assert (draft.body_markdown, draft.title) == ("AGENT body", "Unfinished")
    resp = client.post(url, {**_the_edit_form(client.get(url).content.decode()), "title": ["Mine"]})
    assert resp.status_code == 302
    draft.refresh_from_db()
    assert (draft.body_markdown, draft.title) == ("AGENT body", "Mine")


@pytest.mark.parametrize(
    "which, mine, theirs",
    [
        ("basics", ("name", "Mine"), ("tagline", "AGENT tagline")),
        ("newsletter", ("newsletter_from_name", "Me"), ("name", "Agent named")),
    ],
)
def test_blog_settings_dont_undo_an_agents_edit(client, owner, blog, which, mine, theirs):
    client.force_login(owner)
    url = f"{STUDIO}/{blog.slug}/settings/"
    parser = _FormFields()
    parser.feed(client.get(url).content.decode())
    form = next(f for f in parser.forms if ["which", which] in f["fields"])
    data: dict[str, list[str]] = {}
    for name, value in form["fields"]:
        data.setdefault(name, []).append(value)
    assert "_row_version" in data
    _agent(owner, "update_blog", {"id": blog.pk, theirs[0]: theirs[1]})
    data[mine[0]] = [mine[1]]
    resp = client.post(url, data)
    assert resp.status_code == 200, resp.get("Location")
    assert "Someone saved this since you opened it" in resp.content.decode()
    blog.refresh_from_db()
    assert getattr(blog, theirs[0]) == theirs[1] and getattr(blog, mine[0]) != mine[1]
