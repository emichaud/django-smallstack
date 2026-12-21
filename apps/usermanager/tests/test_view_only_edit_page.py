"""G4-4: a staff member holding ``accounts.view_user`` but not ``change_user``
opens an account's page read-only: no Save, no account actions, every field
disabled, and a post is refused (the page used to offer a Save that 403'd)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

pytestmark = pytest.mark.django_db
User = get_user_model()


def test_a_view_only_staff_member_gets_the_page_without_save():
    viewer = User.objects.create_user("g44-viewer", password="pw", is_staff=True)
    viewer.user_permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="view_user"))
    target = User.objects.create_user("g44-target", password="pw", first_name="Kept")
    client = Client()
    client.force_login(User.objects.get(pk=viewer.pk))
    url = reverse("manage/users-update", kwargs={"pk": target.pk})
    resp = client.get(url)
    html = resp.content.decode()
    assert resp.status_code == 200
    assert '<button type="submit" class="btn-save">' not in html
    assert "manage/users/%d/send-link/" % target.pk not in html and "Unlock account</button>" not in html
    assert "Read-only: changing an account needs the <code>accounts.change_user</code> permission" in html
    assert all(field.disabled for field in resp.context["form"].fields.values())
    assert client.post(url, {"username": "g44-target", "first_name": "Changed"}).status_code == 403
    target.refresh_from_db()
    assert target.first_name == "Kept"
