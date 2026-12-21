"""G4-4: Explorer's UserProfile edit page (the shipped SectionedFormDisplay)
left its required ``user`` field out of every section, so the page never saved
and said nothing. A field no section names is shown in a last "More" section."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.profile.models import UserProfile
from apps.smallstack.tests.test_row_versions import _the_edit_form

pytestmark = pytest.mark.django_db


def test_the_explorer_profile_page_saves(client):
    admin = get_user_model().objects.create_superuser("g44-admin", "g44@example.com", "pw-123456")
    person = get_user_model().objects.create_user("g44-person", password="pw-123456")
    profile = UserProfile.objects.get(user=person)
    UserProfile.objects.filter(pk=profile.pk).update(bio="kept bio")
    client.force_login(admin)
    url = f"/smallstack/explorer/accounts/userprofile/{profile.pk}/edit/"
    html = client.get(url).content.decode()
    data = _the_edit_form(html)
    assert data.get("user") == [str(person.pk)]  # the field no section names is on the page
    data["location"] = ["Lisbon"]
    resp = client.post(url, data)
    assert resp.status_code == 302, resp.context["form"].errors if resp.context else resp
    profile.refresh_from_db()
    assert (profile.location, profile.bio, profile.user_id) == ("Lisbon", "kept bio", person.pk)
