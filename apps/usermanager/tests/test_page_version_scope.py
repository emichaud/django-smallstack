"""What an account's edit page is refused over (minors-notes C2-1, C2-2).

G5-2: the User Manager and Explorer user edit pages neither show nor save the
account's groups, so a membership change made while one is open (an agent over
REST, a directory sign-in) doesn't refuse its save. A change to a field the page
does show still does.

G3-10: the User Manager page saves the account's profile fields too (bio,
location, ...), so a change to one of those made meanwhile (the user's own
/profile/edit/) refuses the save instead of being undone by it."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.smallstack.tests.agent_client import Agent
from apps.smallstack.tests.test_row_versions import _the_edit_form

pytestmark = pytest.mark.django_db

STALE = "Someone saved this since you opened it"


def _people(client):
    User = get_user_model()
    admin = User.objects.create_superuser("c21-admin", "c21-admin@example.com", "pw-123456")
    bob = User.objects.create_user("c21-bob", "c21-bob@example.com", "pw-123456", last_name="Before")
    client.force_login(admin)
    return admin, bob


def _manager_url(user):
    return f"/smallstack/manage/users/{user.pk}/edit/"


def test_user_manager_page_saves_over_a_group_change_it_doesnt_show(client):
    admin, bob = _people(client)
    Group.objects.create(name="c21-grp")
    data = _the_edit_form(client.get(_manager_url(bob)).content.decode())
    agent = Agent(admin, access_level="auth")
    resp = agent.rest("PUT", f"/smallstack/api/access/users/{bob.username}/groups/c21-grp/")
    assert resp.status_code == 200, resp.content
    data["last_name"] = ["After"]
    resp = client.post(_manager_url(bob), data)
    assert resp.status_code == 302, STALE in resp.content.decode()
    bob.refresh_from_db()
    assert bob.last_name == "After"
    assert bob.groups.filter(name="c21-grp").exists()  # the page didn't undo the membership


def test_user_manager_page_still_refused_over_a_field_it_shows(client):
    _admin, bob = _people(client)
    data = _the_edit_form(client.get(_manager_url(bob)).content.decode())
    bob.first_name = "Agent"
    bob.save()
    data["last_name"] = ["After"]
    resp = client.post(_manager_url(bob), data)
    assert resp.status_code == 200 and STALE in resp.content.decode()
    bob.refresh_from_db()
    assert bob.last_name == "Before" and bob.first_name == "Agent"


def test_explorer_user_page_saves_over_a_group_change_it_doesnt_show(client):
    admin, bob = _people(client)
    Group.objects.create(name="c21-xgrp")
    url = f"/smallstack/explorer/accounts/user/{bob.pk}/edit/"
    page = client.get(url)
    assert page.status_code == 200
    data = _the_edit_form(page.content.decode())
    assert "groups" not in data  # the page neither shows nor saves them
    agent = Agent(admin, access_level="auth")
    resp = agent.rest("PUT", f"/smallstack/api/access/users/{bob.username}/groups/c21-xgrp/")
    assert resp.status_code == 200, resp.content
    data["last_name"] = ["After"]
    resp = client.post(url, data)
    assert resp.status_code == 302, STALE in resp.content.decode()
    bob.refresh_from_db()
    assert bob.last_name == "After" and bob.groups.filter(name="c21-xgrp").exists()


def test_rest_and_mcp_versions_still_cover_groups(client):
    """The page's narrower version is the page's alone: REST's ETag still moves
    with a membership change (an agent writing the whole row sees it)."""
    from apps.smallstack import row_versions

    _admin, bob = _people(client)
    before = row_versions.version_of(bob)
    bob.groups.add(Group.objects.create(name="c21-etag"))
    assert row_versions.version_of(bob) != before


def test_user_manager_page_refused_over_a_profile_change_made_meanwhile(client):
    """G3-10: the user changes their own bio and location while staff has the
    page open; staff's save (last name only) is refused, not an undo of them."""
    _admin, bob = _people(client)
    data = _the_edit_form(client.get(_manager_url(bob)).content.decode())
    bob_client = type(client)(SERVER_NAME="localhost")
    bob_client.force_login(bob)
    page = bob_client.get("/profile/edit/")
    assert page.status_code == 200
    own = _the_edit_form(page.content.decode())
    own.update(bio=["Mine now"], location=["Lisbon"])
    resp = bob_client.post("/profile/edit/", own)
    assert resp.status_code == 302, resp.content.decode()[:2000]
    bob.profile.refresh_from_db()
    assert bob.profile.bio == "Mine now"

    data["last_name"] = ["After"]
    resp = client.post(_manager_url(bob), data)
    assert resp.status_code == 200 and STALE in resp.content.decode()
    bob.refresh_from_db()
    bob.profile.refresh_from_db()
    assert bob.last_name == "Before"
    assert (bob.profile.bio, bob.profile.location) == ("Mine now", "Lisbon")


def test_user_manager_page_saves_over_a_profile_field_it_doesnt_save(client):
    """The user switching their own palette doesn't refuse the page: it neither
    shows nor saves theme or palette, and the save keeps the new one."""
    _admin, bob = _people(client)
    data = _the_edit_form(client.get(_manager_url(bob)).content.decode())
    bob.profile.color_palette = "purple"
    bob.profile.save(update_fields=["color_palette"])
    data["last_name"] = ["After"]
    resp = client.post(_manager_url(bob), data)
    assert resp.status_code == 302, STALE in resp.content.decode()
    bob.refresh_from_db()
    bob.profile.refresh_from_db()
    assert bob.last_name == "After" and bob.profile.color_palette == "purple"


def test_user_manager_page_saves_when_nothing_moved(client):
    _admin, bob = _people(client)
    data = _the_edit_form(client.get(_manager_url(bob)).content.decode())
    data["last_name"] = ["After"]
    data["profile-bio"] = ["Typed by staff"]
    resp = client.post(_manager_url(bob), data)
    assert resp.status_code == 302
    bob.refresh_from_db()
    bob.profile.refresh_from_db()
    assert bob.last_name == "After" and bob.profile.bio == "Typed by staff"


def test_blog_console_post_page_still_covers_the_tags_it_saves(client):
    """The post form saves tags through ``tag_names`` (no ``tags`` field), and
    says so: an agent's tag change made while the page is open still refuses."""
    from apps.blog.models import Blog, Post, Tag

    admin, _bob = _people(client)
    blog = Blog.objects.create(name="c21 blog", slug="c21-blog", owner=admin)
    post = Post.objects.create(blog=blog, title="c21 post", slug="c21-post", body_markdown="x", author=admin)
    url = f"/smallstack/blog/posts/{post.pk}/edit/"
    data = _the_edit_form(client.get(url).content.decode())
    post.tags.add(Tag.objects.create(blog=blog, name="agent-tag", slug="agent-tag"))
    data["title"] = ["c21 retitled"]
    resp = client.post(url, data)
    assert resp.status_code == 200 and STALE in resp.content.decode()
    assert list(post.tags.values_list("name", flat=True)) == ["agent-tag"]
