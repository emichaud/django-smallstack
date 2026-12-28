"""A plain-text excerpt reaches every surface as text, and only a response
that is the same for everyone may be cached publicly.

Evaluation 56, round 2 (H2):

* H2-1: ``derive_excerpt`` un-escapes ``&lt;…&gt;`` (it is plain text), and the
  feeds put the excerpt in their HTML slots unescaped, so a feed reader got
  ``<script>`` an author wrote as text as markup.
* H2-2: a code span holding ``<`` lost its text, because ``strip_tags`` ran on
  the markdown source.
* H2-6: the public blog JSON was ``Cache-Control: public`` for members and
  private blogs too.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest
from django.utils import timezone

from apps.blog.models import Blog, derive_excerpt

from .conftest import _make_post

pytestmark = pytest.mark.django_db

BODY = "Text &lt;script&gt;alert(6)&lt;/script&gt; and <b>raw</b> `<details>` here.\n\nMore."
TEXT = "Text <script>alert(6)</script> and raw <details> here."
ATOM = "{http://www.w3.org/2005/Atom}"


@pytest.fixture
def html_post(blog, owner):
    return _make_post(
        blog=blog,
        author=owner,
        title="About tags",
        slug="about-tags",
        body_markdown=BODY,
        status="published",
        published_at=timezone.now(),
    )


# ── H2-2: code keeps its code ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "body, expected",
    [
        ("The `<details>` element is neat.", "The <details> element is neat."),
        ("Use ``a `<b>` c`` here.", "Use a `<b>` c here."),
        ("Raw <img src=x onerror=alert(1)> gone, `<kept>` kept.", "Raw gone, <kept> kept."),
        # A backslash before "<" is no markdown escape: it reads as on the page.
        ("Escaped \\*star\\* and \\<b\\>", "Escaped *star* and \\<b>"),
    ],
)
def test_a_code_span_keeps_its_angle_brackets(body, expected):
    assert derive_excerpt(body) == expected


# ── H2-1: plain text, escaped wherever it is emitted ────────────────────────


def test_the_stored_excerpt_is_the_plain_text(html_post):
    assert html_post.excerpt == TEXT


@pytest.mark.parametrize("fmt", ["rss", "atom"])
def test_a_feed_carries_the_excerpt_as_escaped_html(client, blog, html_post, fmt):
    resp = client.get(f"/blog/{blog.slug}/feed.{fmt}")
    assert resp.status_code == 200
    root = ET.fromstring(resp.content)
    if fmt == "atom":
        entry = root.find(f"{ATOM}entry")
        summary = entry.find(f"{ATOM}summary")
        assert summary.get("type") == "html"
        html = summary.text
    else:
        html = root.find("channel/item/description").text
    # What a reader renders as HTML: the tags are text in it, not markup.
    assert "<script" not in html and "<details" not in html
    assert "&lt;script&gt;alert(6)&lt;/script&gt;" in html and "&lt;details&gt;" in html


def test_the_json_feed_summary_is_the_plain_text_with_no_markup_bytes(client, blog, html_post):
    resp = client.get(f"/blog/{blog.slug}/feed.json")
    assert b"<script" not in resp.content and b"<details" not in resp.content
    assert json.loads(resp.content)["items"][0]["summary"] == TEXT


def test_the_site_feeds_escape_it_too(client, html_post):
    rss = client.get("/feed/blog.rss").content.decode()
    item = ET.fromstring(rss).find("channel/item/description").text
    assert "<script" not in item and "&lt;script&gt;" in item
    site_json = client.get("/blog/feed.json")
    assert b"<script" not in site_json.content
    assert json.loads(site_json.content)["items"][0]["summary"] == TEXT


@pytest.mark.parametrize("which", ["list", "detail"])
def test_the_read_api_sends_the_plain_text_with_no_markup_bytes(client, blog, html_post, which):
    url = f"/blog/api/blogs/{blog.slug}/posts/"
    if which == "detail":
        url += f"{html_post.slug}/"
    resp = client.get(url)
    assert b"<script" not in resp.content and b"<details" not in resp.content
    data = resp.json()
    post = data["post"] if which == "detail" else data["posts"][0]
    assert post["excerpt"] == TEXT


def test_the_page_and_opengraph_escape_it(client, blog, html_post):
    html = client.get(html_post.get_absolute_url()).content.decode()
    assert "<script>alert(6)" not in html
    assert 'og:description" content="Text &lt;script&gt;alert(6)&lt;/script&gt;' in html


def test_a_written_excerpt_with_markup_is_escaped_in_the_feed_too(client, blog, owner):
    _make_post(
        blog=blog,
        author=owner,
        title="Written",
        slug="written",
        body_markdown="Body.",
        excerpt='<img src=x onerror="alert(1)"> hi',
        status="published",
        published_at=timezone.now(),
    )
    summary = ET.fromstring(client.get(f"/blog/{blog.slug}/feed.atom").content)
    text = summary.find(f"{ATOM}entry/{ATOM}summary").text
    assert "<img" not in text and "&lt;img" in text


# ── H2-6: only an answer that is the same for everyone is public ────────────


def _cache(resp):
    assert resp.status_code == 200, resp.status_code
    return resp["Cache-Control"]


def test_an_anonymous_answer_about_a_public_blog_is_public(client, blog, post):
    for url in (
        "/blog/api/blogs/",
        f"/blog/api/blogs/{blog.slug}/posts/",
        f"/blog/api/blogs/{blog.slug}/posts/{post.slug}/",
        f"/blog/api/blogs/{blog.slug}/tags/",
    ):
        assert _cache(client.get(url)) == "public, max-age=60", url
    for fmt in ("rss", "atom", "json"):
        assert _cache(client.get(f"/blog/{blog.slug}/feed.{fmt}")) == "public, max-age=300"


def test_a_members_or_private_blog_is_never_shared_cache(client, owner, other_user, members_blog, private_blog):
    for b in (members_blog, private_blog):
        _make_post(
            blog=b,
            author=owner,
            title=f"In {b.slug}",
            slug=f"in-{b.slug}",
            body_markdown="Members only.",
            status="published",
            published_at=timezone.now(),
        )
    client.force_login(other_user)
    assert _cache(client.get("/blog/api/blogs/")).startswith("private")
    assert _cache(client.get(f"/blog/api/blogs/{members_blog.slug}/posts/")) == "private, max-age=60"
    assert _cache(client.get(f"/blog/api/blogs/{members_blog.slug}/posts/in-{members_blog.slug}/")).startswith(
        "private"
    )
    assert _cache(client.get(f"/blog/{members_blog.slug}/feed.rss")) == "private, max-age=300"
    client.force_login(owner)
    assert _cache(client.get(f"/blog/api/blogs/{private_blog.slug}/posts/")) == "private, max-age=60"
    assert _cache(client.get(f"/blog/{private_blog.slug}/feed.json")) == "private, max-age=300"
    assert members_blog.visibility == Blog.Visibility.MEMBERS


def test_a_signed_in_reader_of_a_public_blog_is_private_too(client, blog, owner, draft):
    """An owner's answer can hold their drafts (``viewable_posts``)."""
    client.force_login(owner)
    assert _cache(client.get(f"/blog/api/blogs/{blog.slug}/posts/")) == "private, max-age=60"
