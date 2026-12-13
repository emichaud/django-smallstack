"""Every page carries a <meta name="description"> (page-experience PX-11).

The snippet a search engine shows under the title. Pages built on the base
template default to BRAND_TAGLINE; a help article uses its own frontmatter
description, for the social preview (og:description) too.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]


def _meta(html: str, attr: str, name: str) -> list[str]:
    return re.findall(rf'<meta {attr}="{name}" content="([^"]*)">', html)


@override_settings(BRAND_TAGLINE="Tagline for the meta test")
def test_a_base_page_defaults_to_the_brand_tagline(client) -> None:
    html = client.get(reverse("help:index")).content.decode()
    assert _meta(html, "name", "description") == ["Tagline for the meta test"]


def test_a_help_article_uses_its_own_description(client) -> None:
    text = (ROOT / "apps/smallstack/docs/theming.md").read_text()
    description = re.search(r"^description: (.+)$", text, re.M).group(1).strip().strip("\"'")
    html = client.get(reverse("help:section_detail", args=["smallstack", "theming"])).content.decode()
    assert _meta(html, "name", "description") == [description]
    assert _meta(html, "property", "og:description") == [description]


def test_the_public_status_page_has_one(client) -> None:
    resp = client.get(reverse("public_status"))
    if resp.status_code != 200:
        pytest.skip("this project doesn't serve the public status page")
    assert len(_meta(resp.content.decode(), "name", "description")) == 1
