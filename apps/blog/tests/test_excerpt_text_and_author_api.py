"""A derived excerpt is the paragraph's *text*; the read API names its author.

Evaluation 56 (T1-1, T1-2): ``derive_excerpt`` kept inline markdown, so raw
``**`` and ``[text](url)`` reached the reader list, the feeds, search snippets
and every front end; and the public read API gave the author as a bare
username with no way to list one author's posts.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from apps.blog import service
from apps.blog.models import (
    RENDERER_VERSION,
    Post,
    derive_excerpt,
    legacy_derive_excerpt_v1,
)

pytestmark = pytest.mark.django_db

BODY = (
    "# Launch notes\n\n"
    "We shipped it **weeks later**. See [the docs](https://x.io) and `code`, "
    "*then* ![a chart](/c.png) __rest__.\n\n"
    "Second paragraph."
)
TEXT = "We shipped it weeks later. See the docs and code, then rest."


# ── T1-1: derive_excerpt ────────────────────────────────────────────────────


def test_the_excerpt_is_the_rendered_text_not_the_markdown():
    assert derive_excerpt(BODY) == TEXT


@pytest.mark.parametrize(
    "body, expected",
    [
        ("**Bold** start of a line.", "Bold start of a line."),
        ("- **Item** one\n- item two", "Item one item two"),
        ("1. First *step*\n2. Second", "First step Second"),
        ("***\n\nAfter a rule.", "After a rule."),
        ("Escaped \\*stars\\* stay.", "Escaped *stars* stay."),
        ("Tom &amp; Jerry < Spike", "Tom & Jerry < Spike"),
        ("<b>Raw</b> html opener.", "Raw html opener."),
        ("~~~\nfenced\n~~~\n\nProse.", "Prose."),
    ],
)
def test_inline_markup_reads_as_on_the_page(body, expected):
    assert derive_excerpt(body) == expected


def test_length_rules_are_kept():
    out = derive_excerpt("**" + "x" * 500 + "**", limit=50)
    assert len(out) == 50 and out.endswith("…") and "*" not in out
    assert derive_excerpt("# Only a heading") == ""
    assert derive_excerpt("") == ""


def _post(blog, owner, **kw):
    defaults = dict(
        blog=blog, author=owner, title="Launch notes", slug="launch",
        body_markdown=BODY, status=Post.Status.PUBLISHED,
        published_at=timezone.now() - timezone.timedelta(hours=1),
    )
    defaults.update(kw)
    post = Post(**defaults)
    service.render_body(post)
    post.save()
    return post


def test_every_reader_surface_shows_the_text(client, blog, owner):
    """Drive the real paths: reader list, JSON API, the three feeds."""
    _post(blog, owner)
    surfaces = {
        "list": client.get(f"/blog/{blog.slug}/").content.decode(),
        "api": client.get(f"/blog/api/blogs/{blog.slug}/posts/").json()["posts"][0]["excerpt"],
        "rss": client.get(f"/blog/{blog.slug}/feed.rss").content.decode(),
        "atom": client.get(f"/blog/{blog.slug}/feed.atom").content.decode(),
        "json": client.get(f"/blog/{blog.slug}/feed.json").json()["items"][0]["summary"],
    }
    assert surfaces["api"] == TEXT
    assert surfaces["json"] == TEXT
    for name, body in surfaces.items():
        assert "weeks later" in body, name
        assert "**weeks later**" not in body, name
        assert "[the docs](" not in body, name


def test_rerender_re_derives_a_v1_excerpt_but_keeps_a_written_one(blog, owner):
    derived = _post(blog, owner, slug="derived")
    written = _post(blog, owner, slug="written", excerpt="My **own** words.")
    # As a v1 install left them: the derived excerpt is the raw paragraph.
    Post.objects.filter(pk=derived.pk).update(
        excerpt=legacy_derive_excerpt_v1(BODY), html_renderer_version=1
    )
    Post.objects.filter(pk=written.pk).update(html_renderer_version=1)

    call_command("blog_rerender", stdout=None)

    derived.refresh_from_db()
    written.refresh_from_db()
    assert derived.excerpt == TEXT
    assert derived.html_renderer_version == RENDERER_VERSION
    assert written.excerpt == "My **own** words."


# ── T1-2: author_detail + ?author= ──────────────────────────────────────────


def test_post_payload_has_author_detail_and_keeps_author(client, blog, post, owner):
    owner.first_name, owner.last_name = "Olive", "Owner"
    owner.save()
    data = client.get(f"/blog/api/blogs/{blog.slug}/posts/{post.slug}/").json()["post"]
    assert data["author"] == "owner"  # unchanged, backward compatible
    assert data["author_detail"] == {
        "username": "owner",
        "display_name": "Olive Owner",
        "avatar_url": None,
        "profile_url": "/profile/owner/",
    }
    assert "email" not in str(data["author_detail"])
    assert "owner@example.test" not in client.get(
        f"/blog/api/blogs/{blog.slug}/posts/"
    ).content.decode()


def test_profile_display_name_and_avatar(client, blog, post, owner):
    profile = owner.profile
    profile.display_name = "O. the Owner"
    profile.profile_photo.name = "profiles/photos/o.png"
    profile.save()
    item = client.get(f"/blog/api/blogs/{blog.slug}/posts/").json()["posts"][0]
    assert item["author_detail"]["display_name"] == "O. the Owner"
    assert item["author_detail"]["avatar_url"].endswith("profiles/photos/o.png")

    with override_settings(SMALLSTACK_PUBLIC_PROFILES=False):
        detail = client.get(f"/blog/api/blogs/{blog.slug}/posts/").json()["posts"][0][
            "author_detail"
        ]
    assert detail["avatar_url"] is None and detail["profile_url"] is None
    assert detail["display_name"] == "O. the Owner"


def test_author_filter_lists_one_authors_posts(client, blog, post, owner):
    guest = get_user_model().objects.create_user(username="guest", password="pw")
    _post(blog, guest, slug="by-guest", title="By guest")
    url = f"/blog/api/blogs/{blog.slug}/posts/"
    assert {p["slug"] for p in client.get(url).json()["posts"]} == {post.slug, "by-guest"}

    mine = client.get(url, {"author": "owner"}).json()
    assert [p["slug"] for p in mine["posts"]] == [post.slug] and mine["count"] == 1
    theirs = client.get(url, {"author": "guest"}).json()
    assert [p["author_detail"]["username"] for p in theirs["posts"]] == ["guest"]
    nobody = client.get(url, {"author": "nobody"})
    assert nobody.status_code == 200 and nobody.json()["posts"] == []


def test_author_filter_does_not_reveal_drafts(client, blog, post, draft):
    data = client.get(f"/blog/api/blogs/{blog.slug}/posts/", {"author": "owner"}).json()
    assert draft.slug not in {p["slug"] for p in data["posts"]}
