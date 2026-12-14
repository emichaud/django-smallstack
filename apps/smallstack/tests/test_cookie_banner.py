"""The cookie banner works without JavaScript and isn't the page's LCP (main-review T1-3, T1-8 / PX-5).

The banner is server-rendered, so with scripts off it showed for good: its
Accept was a ``data-ss-action`` button that only JavaScript could act on. It is
now a form that POSTs to ``cookie_consent``, which sets the cookie the server
reads and redirects back; with JavaScript, cookie_banner.js does the same
without the round trip.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.urls import reverse

THEME_CSS = Path(__file__).resolve().parents[1] / "static/smallstack/css/theme.css"
_FORM = re.compile(r'<form[^>]*id="cookie-banner"[^>]*>', re.S)


@pytest.fixture
def anon(client):
    client.defaults["SERVER_NAME"] = "localhost"
    return client


@pytest.mark.django_db
def test_the_banner_is_a_form_that_posts_consent(anon):
    html = anon.get("/smallstack/help/").content.decode()
    form = _FORM.search(html)
    assert form, "no banner form"
    assert 'method="post"' in form.group(0)
    assert f'action="{reverse("cookie_consent")}"' in form.group(0)
    banner = html[form.start() : html.index("</form>", form.start())]
    assert 'name="csrfmiddlewaretoken"' in banner
    assert 'name="next" value="/smallstack/help/"' in banner
    assert re.search(r'<button[^>]*type="submit"', banner)


@pytest.mark.django_db
def test_accept_without_javascript_sets_the_cookie_and_goes_back(anon):
    response = anon.post(reverse("cookie_consent"), {"next": "/smallstack/help/?q=a"})
    assert response.status_code == 302
    assert response["Location"] == "/smallstack/help/?q=a"
    cookie = response.cookies["cookie_consent"]
    assert cookie.value == "accepted"
    assert int(cookie["max-age"]) == 365 * 24 * 3600
    assert cookie["samesite"] == "Lax"
    assert cookie["path"] == "/"
    # Read back: the next page leaves the banner out.
    assert 'id="cookie-banner"' not in anon.get("/smallstack/help/").content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("next_url", ["https://evil.example/", "//evil.example/x", "/\\evil.example", "", None])
def test_accept_never_redirects_off_site(anon, next_url):
    data = {} if next_url is None else {"next": next_url}
    response = anon.post(reverse("cookie_consent"), data)
    assert response.status_code == 302
    assert response["Location"] == "/"
    assert response.cookies["cookie_consent"].value == "accepted"


@pytest.mark.django_db
def test_accept_needs_post_and_a_csrf_token(client):
    from django.test import Client

    assert client.get(reverse("cookie_consent"), SERVER_NAME="localhost").status_code == 405
    strict = Client(enforce_csrf_checks=True, SERVER_NAME="localhost")
    response = strict.post(reverse("cookie_consent"), {"next": "/"})
    assert response.status_code == 403
    assert "cookie_consent" not in response.cookies


def test_the_banner_is_not_painted_with_the_page():
    """Lighthouse picked the banner's text as the LCP element on a first visit
    (it's often the largest text block). It now fades in after the page's first
    paint; an element painted at opacity 0 isn't an LCP candidate."""
    css = THEME_CSS.read_text()
    rule = re.search(r"\.cookie-banner\s*\{([^}]*)\}", css)
    assert rule and re.search(r"animation:\s*cookie-banner-in\b[^;]*\bboth\b", rule.group(1)), rule
    keyframes = re.search(r"@keyframes cookie-banner-in\s*\{\s*from\s*\{\s*opacity:\s*0", css)
    assert keyframes


def test_the_unseen_banner_takes_no_taps_and_reduced_motion_has_no_fade():
    """main-review G1-10: for its first 0.5s the banner was at opacity 0 but
    took taps (a tap at the bottom of the screen accepted unseen), and the fade
    ignored prefers-reduced-motion."""
    css = THEME_CSS.read_text()
    keyframes = re.search(r"@keyframes cookie-banner-in\s*\{(.*?)\}\s*\}", css, re.S)
    assert keyframes
    start = re.search(r"from\s*\{([^}]*)\}", keyframes.group(0)).group(1)
    end = re.search(r"to\s*\{([^}]*)\}", keyframes.group(0)).group(1)
    assert "pointer-events: none" in start and "pointer-events: auto" in end
    reduced = re.search(
        r"@media \(prefers-reduced-motion: reduce\)\s*\{\s*\.cookie-banner\s*\{([^}]*)\}", css
    )
    assert reduced, "no reduced-motion rule for the banner"
    assert "animation-duration: 1ms" in reduced.group(1) and "step-end" in reduced.group(1)
