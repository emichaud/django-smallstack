"""The drawn wordmark is the project's BRAND_NAME (main-review G6-3).

It always read "Django SmallStack", on screen and to screen readers, whatever
BRAND_NAME said. The default name keeps the stock look ("Django" + accented
"SmallStack"); any other name is drawn the same way, its last word accented.
"""

from __future__ import annotations

import re

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db

_WORD = re.compile(
    r'<span class="brand-word"><span class="brand-word-main">([^<]*)</span> ?'
    r'<span class="brand-word-accent">([^<]*)</span></span>'
)


def _words(path: str) -> list[tuple[str, str]]:
    return _WORD.findall(Client(SERVER_NAME="localhost").get(path).content.decode())


@pytest.mark.parametrize("path", ["/", "/smallstack/help/", "/smallstack/accounts/login/"])
def test_the_default_name_keeps_the_stock_wordmark(path) -> None:
    words = _words(path)
    assert words and set(words) == {("Django", "SmallStack")}


@pytest.mark.parametrize("path", ["/", "/smallstack/help/", "/smallstack/accounts/login/"])
def test_a_project_name_is_drawn(settings, path) -> None:
    settings.BRAND_NAME = "Northwind Field Services Portal"
    words = _words(path)
    assert words and set(words) == {("Northwind Field Services", "Portal")}
    html = Client(SERVER_NAME="localhost").get(path).content.decode()
    assert "Django</span>" not in html


def test_a_one_word_name(settings) -> None:
    settings.BRAND_NAME = "Acme"
    html = Client(SERVER_NAME="localhost").get("/").content.decode()
    assert '<span class="brand-word"><span class="brand-word-accent">Acme</span></span>' in html
