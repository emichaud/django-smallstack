"""HTML and JSON responses are gzipped for clients that accept it (page-experience PX-2)."""

import gzip

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

pytestmark = pytest.mark.django_db

GZIP = "django.middleware.gzip.GZipMiddleware"


@pytest.fixture
def compressing() -> None:
    # A project may compress at a proxy in front instead and drop the middleware.
    if GZIP not in settings.MIDDLEWARE:
        pytest.skip("GZipMiddleware removed from MIDDLEWARE (compression handled elsewhere)")


def test_page_is_gzipped_when_accepted(compressing: None) -> None:
    resp = Client().get(reverse("login"), HTTP_ACCEPT_ENCODING="gzip, br")
    assert resp.status_code == 200
    assert resp["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in resp["Vary"]
    assert b"<html" in gzip.decompress(resp.content).lower()


def test_page_is_plain_when_gzip_not_accepted(compressing: None) -> None:
    resp = Client().get(reverse("login"))
    assert resp.status_code == 200
    assert not resp.has_header("Content-Encoding")


def test_gzip_sits_below_whitenoise() -> None:
    """Below WhiteNoise so pre-compressed static files never pass through gzip again."""
    mw = settings.MIDDLEWARE
    if GZIP not in mw or "whitenoise.middleware.WhiteNoiseMiddleware" not in mw:
        pytest.skip("GZip or WhiteNoise not in MIDDLEWARE")
    assert mw.index(GZIP) > mw.index("whitenoise.middleware.WhiteNoiseMiddleware")
