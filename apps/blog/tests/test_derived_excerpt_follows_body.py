"""D5-2 (evaluation 56): an excerpt the author didn't write follows the body.

A derived excerpt is stored on create, and every edit surface submits it back
unchanged with the new body, so it used to stay describing the old text in
lists, feeds, search and OpenGraph. Each edit path is driven here as its user
drives it; an excerpt the author wrote must survive every one of them.
"""

from __future__ import annotations

import pytest

from apps.blog import service
from apps.blog.models import Post
from apps.runbook import service as runbook_service
from apps.runbook.models import Document, Runbook
from apps.smallstack.tests.agent_client import Agent
from apps.smallstack.tests.test_row_versions import _the_edit_form

pytestmark = pytest.mark.django_db

OLD = "Old first paragraph."
NEW = "New first paragraph."


@pytest.fixture
def derived(blog, owner):
    post = service.create_post(blog, title="T", body_markdown=OLD, actor=owner)
    assert post.excerpt == OLD
    return post


@pytest.fixture
def written(blog, owner):
    post = service.create_post(blog, title="W", body_markdown=OLD, excerpt="My own summary.", actor=owner)
    return post


def _excerpt(post):
    return Post.objects.get(pk=post.pk).excerpt


def test_service_update(derived, written, owner):
    service.update_post(derived, actor=owner, body_markdown=NEW)
    service.update_post(written, actor=owner, body_markdown=NEW)
    assert (_excerpt(derived), _excerpt(written)) == (NEW, "My own summary.")


def test_an_excerpt_written_in_the_same_edit_is_kept(derived, owner):
    service.update_post(derived, actor=owner, body_markdown=NEW, excerpt="Typed now.")
    assert _excerpt(derived) == "Typed now."


def test_studio_editor_page(client, owner, blog, derived, written):
    client.force_login(owner)
    for post, expected in ((derived, NEW), (written, "My own summary.")):
        url = f"/my/blogs/{blog.slug}/posts/{post.pk}/"
        data = _the_edit_form(client.get(url).content.decode())
        assert [v.strip() for v in data["excerpt"]] == [post.excerpt], "the page posts the stored excerpt back"
        data["body_markdown"] = [NEW]
        resp = client.post(url, data)
        assert resp.status_code == 302, resp.content.decode()[:500]
        assert _excerpt(post) == expected


def test_console_edit_page(client, owner, derived, written):
    client.force_login(owner)
    for post, expected in ((derived, NEW), (written, "My own summary.")):
        url = f"/smallstack/blog/posts/{post.pk}/edit/"
        data = _the_edit_form(client.get(url).content.decode())
        data["body_markdown"] = [NEW]
        resp = client.post(url, data)
        assert resp.status_code == 302, resp.content.decode()[:500]
        assert _excerpt(post) == expected


def test_rest_patch(owner, derived, written):
    agent = Agent(owner)
    for post, expected in ((derived, NEW), (written, "My own summary.")):
        resp = agent.rest("PATCH", f"/smallstack/api/blog/posts/{post.pk}/", {"body_markdown": NEW})
        assert resp.status_code == 200, resp.content
        assert _excerpt(post) == expected


def test_mcp_update_blog_post(owner, derived, written):
    agent = Agent(owner)
    for post, expected in ((derived, NEW), (written, "My own summary.")):
        agent.tool("update_blog_post", {"id": post.pk, "body_markdown": NEW})
        assert _excerpt(post) == expected


def test_runbook_resync(blog, owner):
    runbook = Runbook.objects.create(name="Ops", slug="ops", owner=owner)
    result = runbook_service.put_document(runbook=runbook, key="k", body=OLD, title="K", actor=owner)
    post = service.publish_document(Document.objects.get(pk=result.id), blog, actor=owner)
    assert _excerpt(post) == OLD
    runbook_service.put_document(runbook=runbook, key="k", body=NEW, actor=owner)
    service.resync_post(Post.objects.get(pk=post.pk), actor=owner)
    assert _excerpt(post) == NEW
