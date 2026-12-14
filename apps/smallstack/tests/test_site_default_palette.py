"""The palette menus offer "Site default" and mark what was chosen (main-review G3-7)."""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

pytestmark = pytest.mark.django_db


def _active(html: str, cls: str) -> list[str]:
    tags = re.findall(rf'<button type="button" class="{cls}( active)?\s*"\s+data-palette="([^"]*)"', html)
    assert tags, f"no {cls} swatches"
    assert "" in [p for _, p in tags], f"no Site default {cls}"
    return [p for a, p in tags if a]


@pytest.mark.parametrize(("stored", "marked"), [("", [""]), ("orange", ["orange"])])
@pytest.mark.parametrize(
    ("path", "cls"), [("/smallstack/help/", "palette-swatch"), ("/profile/edit/", "palette-swatch-inline")]
)
def test_the_choice_is_marked_site_default_included(stored, marked, path, cls, settings) -> None:
    settings.SMALLSTACK_COLOR_PALETTE = "purple"
    user = get_user_model().objects.create_user("c3_pal", "p@example.test", "x")
    user.profile.color_palette = stored
    user.profile.save()
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    assert _active(client.get(path).content.decode(), cls) == marked
