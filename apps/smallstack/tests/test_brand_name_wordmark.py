"""The drawn wordmark is the project's BRAND_NAME (main-review G6-3).

It always read "Django SmallStack", on screen and to screen readers, whatever
BRAND_NAME said. The default name keeps the stock look ("Django" + accented
"SmallStack"); any other name is drawn the same way, its last word accented.

The wordmark is drawn only with the stock logo, so the tests pin it (and the
name) rather than read the project's, and use pages SmallStack owns: a
project's home page may be its own, or a redirect.
"""

from __future__ import annotations

import re

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db

_PAGES = ["/smallstack/help/", "/smallstack/accounts/login/"]


@pytest.fixture(autouse=True)
def _stock_brand(settings):
    from apps.smallstack.context_processors import STOCK_LOGO, STOCK_LOGO_DARK, STOCK_LOGO_TEXT

    settings.BRAND_NAME = "SmallStack"
    settings.BRAND_LOGO = STOCK_LOGO
    settings.BRAND_LOGO_DARK = STOCK_LOGO_DARK
    settings.BRAND_LOGO_TEXT = STOCK_LOGO_TEXT


_WORD = re.compile(
    r'<span class="brand-word"><span class="brand-word-main">([^<]*)</span> ?'
    r'<span class="brand-word-accent">([^<]*)</span></span>'
)


def _words(path: str) -> list[tuple[str, str]]:
    return _WORD.findall(Client(SERVER_NAME="localhost").get(path).content.decode())


@pytest.mark.parametrize("path", _PAGES)
def test_the_default_name_keeps_the_stock_wordmark(path) -> None:
    words = _words(path)
    assert words and set(words) == {("Django", "SmallStack")}


@pytest.mark.parametrize("path", _PAGES)
def test_a_project_name_is_drawn(settings, path) -> None:
    settings.BRAND_NAME = "Northwind Field Services Portal"
    words = _words(path)
    assert words and set(words) == {("Northwind Field Services", "Portal")}
    html = Client(SERVER_NAME="localhost").get(path).content.decode()
    assert "Django</span>" not in html


def test_a_one_word_name(settings) -> None:
    settings.BRAND_NAME = "Acme"
    html = Client(SERVER_NAME="localhost").get("/smallstack/help/").content.decode()
    assert '<span class="brand-word"><span class="brand-word-accent">Acme</span></span>' in html
