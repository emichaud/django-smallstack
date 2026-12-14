"""/sitemap.xml lists the public pages, and robots.txt points to it (main-review T1-10, G1).

The live-site check warned that there was no sitemap and no ``Sitemap:`` line.
The sitemap holds what an anonymous visitor can read: the home page, the status
page, the legal pages, every help page, and the live posts of public blogs
(``apps.blog.permissions.public_posts``). ``SMALLSTACK_SITEMAP_ENABLED`` turns
both off.
"""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

pytestmark = pytest.mark.django_db


def _client() -> Client:
    return Client(SERVER_NAME="localhost")


def _locs(response) -> set[str]:
    assert response.status_code == 200, response.status_code
    assert response["Content-Type"].startswith("application/xml")
    return set(re.findall(r"<loc>([^<]+)</loc>", response.content.decode()))


@pytest.fixture
def posts():
    from apps.blog.models import Blog, Post

    owner = get_user_model().objects.create_user("c3_sm_owner", "o@example.test", "x")
    public = Blog.objects.create(name="Pub", slug="pub", owner=owner, visibility=Blog.Visibility.PUBLIC)
    members = Blog.objects.create(name="Mem", slug="mem", owner=owner, visibility=Blog.Visibility.MEMBERS)
    past = timezone.now() - timezone.timedelta(hours=1)
    made = {}
    for key, blog, status, when in (
        ("live", public, Post.Status.PUBLISHED, past),
        ("draft", public, Post.Status.DRAFT, None),
        ("scheduled", public, Post.Status.PUBLISHED, timezone.now() + timezone.timedelta(days=1)),
        ("members", members, Post.Status.PUBLISHED, past),
    ):
        made[key] = Post.objects.create(
            blog=blog, author=owner, title=key, slug=key, body_markdown="x", status=status, published_at=when
        )
    return made


def test_the_sitemap_lists_the_public_pages(posts) -> None:
    from apps.help.utils import _resolve_help_url, get_all_sections

    locs = _locs(_client().get("/sitemap.xml"))
    paths = {re.sub(r"^https?://localhost", "", loc) for loc in locs}
    assert {"/", "/status/", "/privacy/", "/terms/"} <= paths
    help_pages = {
        _resolve_help_url(p["slug"], p.get("section", "")) for s in get_all_sections() for p in s["pages"]
    }
    assert help_pages and help_pages <= paths
    assert posts["live"].get_absolute_url() in paths
    for hidden in ("draft", "scheduled", "members"):
        assert posts[hidden].get_absolute_url() not in paths, hidden


def test_every_sitemap_url_answers_an_anonymous_visitor(posts) -> None:
    client = _client()
    for loc in _locs(client.get("/sitemap.xml")):
        path = re.sub(r"^https?://localhost", "", loc)
        assert client.get(path).status_code == 200, path


def test_robots_txt_points_to_the_sitemap() -> None:
    response = _client().get("/robots.txt")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    body = response.content.decode()
    assert "User-agent: *" in body
    assert re.search(r"^Sitemap: https?://localhost/sitemap\.xml$", body, re.M), body


def test_the_sitemap_is_a_setting(settings) -> None:
    settings.SMALLSTACK_SITEMAP_ENABLED = False
    assert _client().get("/sitemap.xml").status_code == 404
    body = _client().get("/robots.txt").content.decode()
    assert "User-agent: *" in body and "Sitemap:" not in body
