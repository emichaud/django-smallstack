"""G3-5: a many-to-many field is part of the row version. Explorer's Group edit
page is opened, an agent takes a permission off the group over REST, then the
page posts what it rendered: refused, and the permission stays off (before, the
save quietly granted it again)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission

from apps.smallstack import row_versions
from apps.smallstack.tests.agent_client import Agent
from apps.smallstack.tests.test_row_versions import _the_edit_form

pytestmark = pytest.mark.django_db

EXPLORER = "/smallstack/explorer/auth/group/"


def _perm(codename):
    return Permission.objects.get(content_type__app_label="accounts", codename=codename)


def test_a_permission_change_moves_the_groups_version():
    group = Group.objects.create(name="g35-unit")
    before = row_versions.version_of(group)
    group.permissions.add(_perm("view_user"))
    assert row_versions.version_of(group) != before


def test_explorer_group_page_doesnt_regrant_a_permission_an_agent_removed(client, settings):
    settings.ROOT_URLCONF = "apps.access.tests.explorer_group_urls"
    admin = get_user_model().objects.create_superuser("g35-admin", "g35@example.com", "pw-123456")
    client.force_login(admin)
    group = Group.objects.create(name="g3-grp")
    group.permissions.add(_perm("view_user"), _perm("change_user"))
    url = f"{EXPLORER}{group.pk}/edit/"
    data = _the_edit_form(client.get(url).content.decode())
    resp = Agent(admin, access_level="auth").rest(
        "DELETE", f"/smallstack/api/access/groups/{group.name}/permissions/accounts.change_user/"
    )
    assert resp.status_code == 200, resp.content
    assert not group.permissions.filter(codename="change_user").exists()
    resp = client.post(url, data)  # saved unchanged, as loaded
    assert resp.status_code == 200 and "Someone saved this since you opened it" in resp.content.decode()
    assert not group.permissions.filter(codename="change_user").exists()


def _page_form(client, url, action):
    from apps.smallstack.tests.test_row_versions import _FormFields

    parser = _FormFields()
    parser.feed(client.get(url).content.decode())
    form = next(
        f for f in parser.forms if f["attrs"].get("action") == action and ["action", "unmark"] not in f["fields"]
    )
    return {name: value for name, value in form["fields"]}


def test_the_access_group_page_rename_doesnt_undo_an_agents_rename(client):
    """C2-25: a page that writes a row's values back with no bound form (the
    Access group page's rename box). An agent renames the group over REST while
    it is open; the page's rename is refused."""
    from django.urls import reverse

    admin = get_user_model().objects.create_superuser("c225-admin", "c225@example.com", "pw-123456")
    client.force_login(admin)
    group = Group.objects.create(name="c225-grp")
    page = reverse("access:group_detail", kwargs={"pk": group.pk})
    action = reverse("access:group_settings", kwargs={"pk": group.pk})
    data = _page_form(client, page, action)
    assert "_row_version" in data and data.get("name") == "c225-grp"
    resp = Agent(admin, access_level="auth").rest(
        "PATCH", f"/smallstack/api/access/groups/{group.name}/", {"name": "agent-named"}
    )
    assert resp.status_code == 200, resp.content
    resp = client.post(action, {**data, "name": "page-named"}, follow=True)
    assert "Someone saved this since you opened it" in resp.content.decode()
    group.refresh_from_db()
    assert group.name == "agent-named"


def test_the_access_group_page_directory_role_doesnt_undo_an_agents_change(client):
    from django.urls import reverse

    admin = get_user_model().objects.create_superuser("c225-dir", "c225d@example.com", "pw-123456")
    client.force_login(admin)
    group = Group.objects.create(name="c225-dir-grp")
    agent = Agent(admin, access_level="auth")
    assert (
        agent.rest(
            "PATCH", f"/smallstack/api/access/groups/{group.name}/", {"directory_role": "Blog.Editors", "staff": False}
        ).status_code
        == 200
    )
    page = reverse("access:group_detail", kwargs={"pk": group.pk})
    action = reverse("access:group_directory", kwargs={"pk": group.pk})
    data = _page_form(client, page, action)
    assert "_row_version" in data and data.get("role") == "Blog.Editors"
    resp = agent.rest(
        "PATCH", f"/smallstack/api/access/groups/{group.name}/", {"directory_role": "Blog.Writers", "staff": False}
    )
    assert resp.status_code == 200, resp.content
    resp = client.post(action, {**data, "role": "Blog.Typed"}, follow=True)
    assert "Someone saved this since you opened it" in resp.content.decode()
    group.managed.refresh_from_db()
    assert group.managed.directory_role == "Blog.Writers"
