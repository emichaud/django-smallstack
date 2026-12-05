"""Eval 48, coder A (G1-3, S1-7): the profile form refuses another account's
email, in any case, with a form error instead of a 500."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def carol(db):
    return User.objects.create_user("e48_carol", email="e48_carol@x.test", password="p")


@pytest.fixture
def dave(client, db):
    user = User.objects.create_user("e48_dave", email="e48_dave@x.test", password="p")
    client.force_login(user)
    return user


@pytest.mark.parametrize("taken", ["e48_carol@x.test", "E48_CAROL@X.TEST"], ids=["exact", "case-variant"])
def test_another_accounts_email_is_a_form_error(client, carol, dave, taken):
    response = client.post(reverse("profile_edit"), {"email": taken})
    assert response.status_code == 200  # the form again, not a 302 and not a 500
    assert "already exists" in response.content.decode()
    dave.refresh_from_db()
    assert dave.email == "e48_dave@x.test"


def test_keeping_or_recasing_your_own_email_and_clearing_it_are_fine(client, carol, dave):
    assert client.post(reverse("profile_edit"), {"email": "E48_Dave@x.test"}).status_code == 302
    dave.refresh_from_db()
    assert dave.email == "E48_Dave@x.test"
    assert client.post(reverse("profile_edit"), {"email": ""}).status_code == 302
    dave.refresh_from_db()
    assert dave.email is None
