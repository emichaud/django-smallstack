"""HTML and JSON responses are gzipped for clients that accept it (page-experience PX-2);
file downloads and already-compressed formats are not (main-review T1-9)."""

import gzip
import io

import pytest
from django.conf import settings
from django.http import FileResponse, HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse

pytestmark = pytest.mark.django_db

GZIP = "apps.smallstack.middleware.CompressionMiddleware"


@pytest.fixture
def compressing() -> None:
    # A project may compress at a proxy in front instead and drop the middleware.
    if GZIP not in settings.MIDDLEWARE:
        pytest.skip("CompressionMiddleware removed from MIDDLEWARE (compression handled elsewhere)")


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


def _through_compression(response: HttpResponse) -> HttpResponse:
    from apps.smallstack.middleware import CompressionMiddleware

    request = RequestFactory().get("/", HTTP_ACCEPT_ENCODING="gzip, br")
    return CompressionMiddleware(lambda r: response)(request)


def test_file_download_keeps_its_length_and_bytes() -> None:
    """A backup download (FileResponse) arrived gzipped without Content-Length,
    so the browser couldn't show progress."""
    body = b"SQLite format 3\x00" + b"a" * 5000
    response = _through_compression(FileResponse(io.BytesIO(body), content_type="application/x-sqlite3"))
    assert not response.has_header("Content-Encoding")
    assert response["Content-Length"] == str(len(body))
    assert b"".join(response.streaming_content) == body


@pytest.mark.parametrize(
    "content_type",
    ["image/png", "image/webp", "video/mp4", "audio/mpeg", "application/zip", "application/gzip", "font/woff2"],
)
def test_already_compressed_formats_are_left_alone(content_type: str) -> None:
    response = _through_compression(HttpResponse(b"x" * 5000, content_type=content_type))
    assert not response.has_header("Content-Encoding")
    assert response.content == b"x" * 5000


@pytest.mark.parametrize("content_type", ["text/html; charset=utf-8", "application/json", "image/svg+xml", "text/csv"])
def test_text_is_still_compressed(content_type: str) -> None:
    response = _through_compression(HttpResponse(b"x" * 5000, content_type=content_type))
    assert response["Content-Encoding"] == "gzip"
    assert gzip.decompress(response.content) == b"x" * 5000
