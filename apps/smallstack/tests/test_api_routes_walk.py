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
from apps.smallstack.template_hygiene import FRAMEWORK_APPS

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


def _is_framework_view(callback: object) -> bool:
    """Whether *callback* is SmallStack's own view (an app in ``FRAMEWORK_APPS``,
    or ``config``), not a project's. The session-JSON list below is SmallStack's;
    a project's own session-only JSON view must not fail a test the project
    can't edit without conflicting on every upstream pull (evaluation 56, H4-2)."""
    view = getattr(callback, "view_class", None) or callback
    module = getattr(view, "__module__", "") or ""
    return module.startswith("config.") or any(module.startswith(f"apps.{app}.") for app in FRAMEWORK_APPS)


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
    assert not unmarked, (
        f"These routes read API tokens but aren't marked as API routes: {unmarked}. Decorate the view with "
        "@api_view or apps.smallstack.authorization.api_route (see docs/skills/custom-api-endpoints.md), "
        "so view-as steps aside for its tokens and its errors are the JSON envelope."
    )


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
    asked whether it should be an API route. Every SmallStack route that answers
    JSON (to anyone, or a signed-in superuser asking for JSON) is now either
    marked or in :data:`SESSION_JSON_ROUTES`. A project's own views are left to
    the project (H4-2)."""
    admin = get_user_model().objects.create_superuser("walk-admin", "w@example.com", "pw")
    session = Client(raise_request_exception=False)
    session.force_login(admin)
    anonymous = Client(raise_request_exception=False)
    found = set()
    for path, callback, _ in _routes():
        if is_api_route(callback) or path.startswith(("/mcp/oauth", "/.well-known/")):
            continue
        if not _is_framework_view(callback):
            continue  # a project's own JSON view: its choice, not this list's (H4-2)
        for client in (anonymous, session):
            if _is_json(client.get(path, HTTP_ACCEPT="application/json")):
                found.add(path)
                break
    assert found - set(SESSION_JSON_ROUTES) == set(), (
        "SmallStack JSON routes neither marked nor listed: mark one that reads API tokens with "
        "authorization.api_route, or add one that answers only the session or anyone to SESSION_JSON_ROUTES"
    )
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


# --- H4-2: a project's own session-only JSON view doesn't fail the walk -------------


def _session_json_view(request):
    from django.http import JsonResponse

    return JsonResponse({"ok": True})


def _urlconf_with(module: str):
    """The project's URLconf plus one session-only JSON route whose view lives in *module*."""
    import types

    from django.urls import include, path

    view = types.FunctionType(_session_json_view.__code__, _session_json_view.__globals__, "project_json")
    view.__module__ = module
    urlconf = types.ModuleType(f"h42_urls_{module.replace('.', '_')}")
    urlconf.urlpatterns = [path("h42/project-json/", view), path("", include("config.urls"))]
    return urlconf


@pytest.mark.parametrize(
    ("module", "fails"),
    [("apps.website.views", False), ("myproject.reports.views", False), ("apps.dashboards.views", True)],
)
def test_only_smallstacks_own_json_views_must_be_listed(settings, module, fails):
    """A project adds a JSON view that answers only the session (a chart's data,
    an autocomplete). It is the project's business: the walk ignores it rather
    than make the project edit this file (H4-2). One in SmallStack's own apps
    still has to be marked or listed."""
    import sys

    from django.urls import clear_url_caches

    urlconf = _urlconf_with(module)
    sys.modules[urlconf.__name__] = urlconf
    settings.ROOT_URLCONF = urlconf.__name__
    clear_url_caches()
    try:
        if fails:
            with pytest.raises(AssertionError, match="neither marked nor listed"):
                test_every_json_route_is_marked_or_listed_as_session_json()
        else:
            test_every_json_route_is_marked_or_listed_as_session_json()
    finally:
        del sys.modules[urlconf.__name__]
        clear_url_caches()
