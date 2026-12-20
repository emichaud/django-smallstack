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


def test_the_sitemap_lists_the_public_pages(settings, posts) -> None:
    from apps.help.utils import _resolve_help_url, get_all_sections

    settings.SMALLSTACK_SITEMAP_HOME = True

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
        status = client.get(path).status_code
        if path == "/" and status != 200:
            pytest.fail(f"/ answers {status}: set SMALLSTACK_SITEMAP_HOME = False when the home page isn't public")
        assert status == 200, path


def test_the_home_page_can_leave_the_sitemap(settings) -> None:
    settings.SMALLSTACK_SITEMAP_HOME = False
    paths = _paths(_client())
    assert "/" not in paths and "/status/" in paths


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


# --- Round 3: the list follows the switches; robots.txt; a missing app (main-review G3-2, G3-4, G3-5) ---


def _paths(client: Client) -> set[str]:
    return {re.sub(r"^https?://localhost", "", loc) for loc in _locs(client.get("/sitemap.xml"))}


@pytest.mark.parametrize(
    ("switch", "gone"),
    [
        ("SMALLSTACK_PUBLIC_STATUS_ENABLED", "/status/"),
        ("SMALLSTACK_DOCS_ENABLED", "/smallstack/help/smallstack/"),
        ("SMALLSTACK_BLOG_PUBLIC_ENABLED", "/blog/pub/live/"),
        ("SMALLSTACK_BLOG_ENABLED", "/blog/pub/live/"),
    ],
)
def test_a_switched_off_surface_leaves_the_sitemap(settings, posts, switch, gone) -> None:
    client = _client()
    assert any(p.startswith(gone) for p in _paths(client)), f"{gone} missing with {switch} on"
    setattr(settings, switch, False)
    paths = _paths(client)
    assert not any(p.startswith(gone) for p in paths), f"{gone} listed with {switch} off"
    for path in paths:
        assert client.get(path).status_code == 200, (switch, path)


def test_a_missing_legal_page_is_left_out(monkeypatch) -> None:
    from config import views

    monkeypatch.setitem(views.LEGAL_PAGES, "terms-of-service", "Terms")
    monkeypatch.setattr("apps.smallstack.sitemaps._legal_page_exists", lambda page: page != "terms-of-service")
    paths = _paths(_client())
    assert "/privacy/" in paths and "/terms/" not in paths


@pytest.mark.parametrize(
    ("robots", "wants_line"),
    [
        ("# The sitemap: generated by the app\nUser-agent: *\nDisallow: /private/\n", True),
        ("User-agent: *\nAllow: /\n# Sitemap: is added below\n", True),
        ("User-agent: *\nSitemap: https://example.com/other.xml\n", False),
        ("User-agent: *\n  sitemap:https://example.com/x.xml\n", False),
    ],
)
def test_only_a_sitemap_directive_counts_as_one(tmp_path, monkeypatch, robots, wants_line) -> None:
    path = tmp_path / "robots.txt"
    path.write_text(robots)
    monkeypatch.setattr("apps.smallstack.sitemaps.finders.find", lambda name: str(path))
    body = _client().get("/robots.txt").content.decode()
    assert robots.rstrip("\n") in body
    assert ("Sitemap: http://localhost/sitemap.xml" in body) is wants_line, body


def test_without_the_sitemaps_app_a_check_warns_and_the_sitemap_is_a_404(monkeypatch) -> None:
    from apps.smallstack import checks, sitemaps

    assert checks.check_sitemaps_app_installed(None) == []
    monkeypatch.setattr(sitemaps, "sitemaps_app_installed", lambda: False)
    warnings = checks.check_sitemaps_app_installed(None)
    assert [w.id for w in warnings] == ["smallstack.W004"]
    assert '"django.contrib.sitemaps"' in warnings[0].hint
    assert _client().get("/sitemap.xml").status_code == 404
    assert "Sitemap:" not in _client().get("/robots.txt").content.decode()


def test_the_check_is_quiet_when_the_sitemap_is_off(settings, monkeypatch) -> None:
    from apps.smallstack import checks, sitemaps

    settings.SMALLSTACK_SITEMAP_ENABLED = False
    monkeypatch.setattr(sitemaps, "sitemaps_app_installed", lambda: False)
    assert checks.check_sitemaps_app_installed(None) == []
