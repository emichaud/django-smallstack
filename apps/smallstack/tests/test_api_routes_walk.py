"""Every JSON API route declares itself, and answers a token client in JSON (evaluation 56, H1-3, H1-5).

Two decisions read ``authorization.api_route``: view-as steps aside for a live
token only on an API route (an HTML page never reads tokens, H1-3), and an API
route's own 404 for an unknown key is the JSON error envelope, not Django's HTML
page (the datasets routes have no ``/api/`` in their path, H1-5). Both are only
as good as the marking, so this walks the URLconf:

* a route that reads tokens (a junk ``Bearer`` gets a JSON 401 and a live one
  doesn't) is marked;
* a marked route, asked by a live token for an unknown key, answers JSON, and
  a 404 is the envelope.
"""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver

from apps.smallstack.authorization import is_api_route
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

_CONVERTER_VALUES = {
    "int": "987654",
    "str": "nope-h1x",
    "slug": "nope-h1x",
    "path": "nope-h1x",
    "uuid": "00000000-0000-0000-0000-000000000000",
}


def _routes() -> list[tuple[str, object, bool]]:
    """(a concrete path, the callback, whether it has a parameter) for every route."""
    found: list[tuple[str, object, bool]] = []

    def walk(patterns, prefix: str) -> None:
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                raw = prefix + str(p.pattern)
                if raw.startswith("^") or "(?P" in raw or "\\" in raw:
                    continue  # a regex route (Django admin, static): no concrete path to build
                params = re.findall(r"<(?:(\w+):)?\w+>", raw)
                concrete = re.sub(
                    r"<(?:(\w+):)?\w+>", lambda m: _CONVERTER_VALUES.get(m.group(1) or "str", "nope-h1x"), raw
                )
                found.append(("/" + concrete, p.callback, bool(params)))

    walk(get_resolver().url_patterns, "")
    return found


def _is_json(resp) -> bool:
    return "json" in resp.get("Content-Type", "")


def test_every_route_that_reads_tokens_declares_itself():
    admin = get_user_model().objects.create_superuser("walk-admin", "w@example.com", "pw")
    raw = APIToken.create_token(user=admin, name="walk", access_level="staff")[1]
    junk = Client(headers={"authorization": "Bearer ssk_junk_h1x_000000000000000000"}, raise_request_exception=False)
    live = Client(headers={"authorization": f"Bearer {raw}"}, raise_request_exception=False)
    unmarked = []
    for path, callback, _ in _routes():
        if is_api_route(callback) or path.startswith(("/mcp/oauth", "/.well-known/")):
            continue  # marked; or OAuth, which reads client credentials, not tokens
        resp = junk.get(path)
        if resp.status_code == 401 and _is_json(resp) and live.get(path).status_code != 401:
            unmarked.append(path)  # a session-only JSON route answers the live token 401 too
    assert not unmarked, f"These routes read API tokens but aren't marked with authorization.api_route: {unmarked}"


def test_an_api_route_answers_an_unknown_key_with_the_envelope():
    admin = get_user_model().objects.create_superuser("walk-admin", "w@example.com", "pw")
    raw = APIToken.create_token(user=admin, name="walk", access_level="staff")[1]
    client = Client(headers={"authorization": f"Bearer {raw}"}, raise_request_exception=False)
    checked, bad = 0, []
    for path, callback, has_param in _routes():
        if not (is_api_route(callback) and has_param):
            continue
        resp = client.get(path)
        checked += 1
        if resp.status_code == 404:
            body = resp.json() if _is_json(resp) else None
            if not (body and body.get("error", {}).get("code") == "not_found"):
                bad.append((path, resp.status_code, resp.get("Content-Type")))
        elif resp.status_code >= 400 and not _is_json(resp):
            bad.append((path, resp.status_code, resp.get("Content-Type")))
    assert checked > 40  # the walk reached the API's keyed routes
    assert not bad, f"API routes that answered an unknown key outside the envelope: {bad}"


#: JSON routes that read no API token, so aren't API routes (evaluation 56
#: H3-5): they answer the session or anyone, and view-as must not step aside
#: for a token sent to them (it would answer as the admin's own session, H1-3).
#: A new JSON route fails the walk below until it is marked (it reads tokens)
#: or listed here (it doesn't).
SESSION_JSON_ROUTES = {
    "/api/auth/password-requirements/": "public: the password rules a sign-up form shows",
    "/blog/api/blogs/": "the public blog's JSON, anonymous or the session",
    "/blog/api/blogs/nope-h1x/posts/": "the public blog's JSON",
    "/blog/api/blogs/nope-h1x/posts/nope-h1x/": "the public blog's JSON",
    "/blog/api/blogs/nope-h1x/tags/": "the public blog's JSON",
    "/blog/feed.json": "a JSON Feed, public",
    "/health/": "the load balancer's health check",
    "/status/json/": "the public status page's JSON",
    "/smallstack/status/json/": "the status page's JSON",
    "/smallstack/help/search-index.json": "the help search index",
    "/smallstack/search/omnibar/": "the omnibar's session lookups",
    "/smallstack/access/export/access.json": "a staff download",
    "/smallstack/access/evidence.json": "a staff download",
    "/smallstack/api/health/stats/nope-h1x/": "a staff page's htmx/JSON helper",
    "/smallstack/api/self-test/": "a staff page's htmx/JSON helper",
    "/smallstack/datasets/browse/nope-h1x/search/nope-h1x/": "the dataset browser's filter lookup",
}


def test_every_json_route_is_marked_or_listed_as_session_json():
    """H3-5: the public blog API answered JSON but was in no list, so nothing
    asked whether it should be an API route. Every route that answers JSON (to
    anyone, or a signed-in superuser asking for JSON) is now either marked or
    in :data:`SESSION_JSON_ROUTES`."""
    admin = get_user_model().objects.create_superuser("walk-admin", "w@example.com", "pw")
    session = Client(raise_request_exception=False)
    session.force_login(admin)
    anonymous = Client(raise_request_exception=False)
    found = set()
    for path, callback, _ in _routes():
        if is_api_route(callback) or path.startswith(("/mcp/oauth", "/.well-known/")):
            continue
        for client in (anonymous, session):
            if _is_json(client.get(path, HTTP_ACCEPT="application/json")):
                found.add(path)
                break
    assert found - set(SESSION_JSON_ROUTES) == set(), "JSON routes neither marked nor listed"
    assert set(SESSION_JSON_ROUTES) - found == set(), "listed routes that no longer answer JSON"


def test_a_routed_404_says_not_found_and_an_unrouted_one_says_no_route():
    """H3-5: an unknown blog on the public blog API (a route, unmarked) is
    "Not found.", not the wording for a path no route matches."""
    client = Client(HTTP_ACCEPT="application/json")
    for path in ("/blog/api/blogs/nope-h3/posts/", "/blog/api/blogs/nope-h3/tags/"):
        resp = client.get(path)
        assert resp.status_code == 404
        assert resp.json()["error"] == {"code": "not_found", "message": "Not found."}, path
    resp = client.get("/api/nothing-routes-here/")
    assert resp.status_code == 404
    assert resp.json()["error"]["message"] == "Not found: no API route here."
