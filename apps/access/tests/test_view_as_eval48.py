"""View as, Test Lab evaluation 48 (round 2): the findings of round 1's T1.

T1-2 only a real sign-out ends a view · T1-3 an expired view's end is recorded
at its expiry · T1-4 the bar is on every HTML page · T1-5 a Bearer request is
not in the view · T1-6 the middleware order is checked · T1-7 the settings and
the request log.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.http import HttpResponse
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.access import view_as
from apps.access.models import AccessEvent
from apps.activity.models import RequestLog
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
Kind = AccessEvent.Kind
BAR = 'class="view-as-bar"'


@pytest.fixture
def admin(client):
    user = User.objects.create_superuser("v48-admin", password="x")
    client.force_login(user)
    return user


@pytest.fixture
def alice():
    return User.objects.create_user("v48-alice", password="x")


@pytest.fixture
def staff():
    from django.contrib.auth.models import Permission

    user = User.objects.create_user("v48-staff", password="x", is_staff=True)
    user.user_permissions.set(Permission.objects.filter(content_type__app_label__in=["auth", "accounts"]))
    return user


def _start(client, target):
    response = client.post(reverse("access:view_as", args=[target.pk]))
    assert response.status_code == 302
    return response


def _viewing(client) -> bool:
    return view_as.SESSION_KEY in client.session


def _ended():
    return AccessEvent.objects.filter(kind=Kind.VIEW_AS_ENDED)


# --- T1-2: only a real sign-out ends a view ----------------------------------------


@pytest.mark.parametrize("url", ["/accounts/logout/", "/smallstack/accounts/logout/"])
def test_a_get_to_a_logout_url_does_not_end_the_view(client, admin, alice, url):
    _start(client, alice)

    client.get(url, HTTP_REFERER="https://evil.example/")

    assert _viewing(client)
    assert not _ended().exists()
    assert "v48-alice" in client.get(reverse("profile")).content.decode()


@pytest.mark.parametrize("route", ["logout", "admin:logout"])
def test_a_post_sign_out_ends_the_view_as_the_admin(client, admin, alice, route):
    _start(client, alice)

    client.post(reverse(route))

    ended = _ended().get()
    assert ended.actor == admin and ended.detail["reason"] == "signed out"


def test_a_sign_out_anywhere_ends_the_view(rf, admin, alice):
    """Another logout path (a custom view, an SSO sign-out) calls
    django.contrib.auth.logout: the user_logged_out signal ends the view."""
    from django.contrib.auth import logout
    from django.contrib.sessions.backends.db import SessionStore

    request = rf.post("/elsewhere/logout/")
    request.session = SessionStore()
    request.user = admin
    view_as.start(request, alice)
    request.session.save()
    request.real_user, request.user = admin, alice
    request.view_as = view_as.ViewAs(user=alice, real_user=admin, started=timezone.now(), until=timezone.now(), back="")

    logout(request)

    ended = _ended().get()
    assert ended.actor == admin and ended.detail["reason"] == "signed out"


# --- T1-3: an expired view ends at its expiry ---------------------------------------


def _backdate(client, days=3):
    session = client.session
    state = session[view_as.SESSION_KEY]
    started = timezone.now() - timedelta(days=days)
    until = started + timedelta(minutes=30)
    state["started"], state["until"] = started.isoformat(), until.isoformat()
    session[view_as.SESSION_KEY] = state
    session.save()
    AccessEvent.objects.filter(kind=Kind.VIEW_AS_STARTED).update(at=started, detail={"until": until.isoformat()})
    return started, until


def test_an_expired_view_is_recorded_as_ending_at_its_expiry(client, admin, alice):
    _start(client, alice)
    view = client.session[view_as.SESSION_KEY].get("view")
    started, until = _backdate(client)

    client.get(reverse("profile"))

    ended = _ended().get()
    assert ended.detail["reason"] == "expired"
    assert ended.detail["seconds"] == 30 * 60  # capped at the limit, not three days
    assert ended.detail["until"] == until.isoformat()
    assert abs((ended.at - until).total_seconds()) < 1
    assert view and ended.detail.get("view") == view


def test_a_view_whose_session_died_is_closed_when_the_admin_comes_back(client, admin, alice):
    _start(client, alice)
    view = client.session[view_as.SESSION_KEY].get("view")
    AccessEvent.objects.filter(kind=Kind.VIEW_AS_STARTED).update(
        detail={"view": view, "minutes": 30, "until": (timezone.now() - timedelta(minutes=1)).isoformat()}
    )
    Session.objects.all().delete()  # the session expired or was cleared: no request ever notices the view

    client.force_login(admin)  # signing in again

    ended = _ended().get()
    assert ended.actor == admin and ended.subject == alice
    assert ended.detail["reason"] == "expired" and view and ended.detail.get("view") == view
    client.force_login(admin)
    assert _ended().count() == 1  # recorded once


# --- T1-4: the bar on every HTML page -----------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/admin/", "/api/docs/", "/blog/", "/status/", "/smallstack/accounts/password_change/"],
)
def test_the_bar_is_on_pages_outside_the_theme(client, admin, staff, path):
    _start(client, staff)

    response = client.get(path, follow=True)

    assert response.status_code == 200, path
    assert response.content.decode().count(BAR) == 1, path


def test_the_bar_is_added_to_any_html_response_once(rf, admin, alice):
    from django.contrib.sessions.backends.db import SessionStore

    request = rf.get("/x/")
    request.session = SessionStore()
    request.user, request.real_user = alice, admin
    request.view_as = view_as.ViewAs(
        user=alice, real_user=admin, started=timezone.now(), until=timezone.now() + timedelta(minutes=5), back=""
    )
    page = view_as.ViewAsReadOnlyMiddleware(lambda r: HttpResponse("<html><body><p>500</p></body></html>"))
    themed = view_as.ViewAsReadOnlyMiddleware(
        lambda r: HttpResponse(f'<html><body><div {BAR}></div></body></html>')
    )
    plain = view_as.ViewAsReadOnlyMiddleware(lambda r: HttpResponse("{}", content_type="application/json"))

    html = page(request).content.decode()
    assert html.count(BAR) == 1 and html.index(BAR) < html.index("</body>")
    assert themed(request).content.decode().count(BAR) == 1
    assert BAR not in plain(request).content.decode()


# --- T1-5: a token request is not in the view ---------------------------------------


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])  # RFC 7235: any case (G2-5)
def test_a_bearer_request_is_not_read_only_while_the_session_views(client, admin, alice, scheme):
    _, raw = APIToken.create_token(user=admin, name="v48", access_level="auth")
    _start(client, alice)
    auth = {"HTTP_AUTHORIZATION": f"{scheme} {raw}"}

    me = client.get("/api/auth/me/", **auth)
    patch = client.patch(
        f"/api/auth/users/{alice.pk}/", json.dumps({"first_name": "Patched"}), content_type="application/json", **auth
    )

    assert me.json()["username"] == "v48-admin"
    assert patch.status_code == 200, patch.content
    alice.refresh_from_db()
    assert alice.first_name == "Patched"
    assert _viewing(client)  # the browser's view goes on


@pytest.mark.parametrize("scheme", ["Basic", "basic"])
def test_a_basic_token_request_is_not_read_only_while_the_session_views(client, admin, alice, scheme):
    """REST reads a Basic header as a token (password slot), so view-as must
    too: it read as the token's owner but its writes were refused as view-as
    (evaluation 56, G4-1)."""
    import base64

    _, raw = APIToken.create_token(user=admin, name="v48b", access_level="auth")
    _start(client, alice)
    auth = {"HTTP_AUTHORIZATION": f"{scheme} " + base64.b64encode(f":{raw}".encode()).decode()}

    me = client.get("/api/auth/me/", **auth)
    patch = client.patch(
        f"/api/auth/users/{alice.pk}/", json.dumps({"first_name": "Basic"}), content_type="application/json", **auth
    )

    assert me.json()["username"] == "v48-admin"
    assert patch.status_code == 200, patch.content
    alice.refresh_from_db()
    assert alice.first_name == "Basic"
    assert _viewing(client)


def _basic(secret: str) -> str:
    import base64

    return "Basic " + base64.b64encode(f":{secret}".encode()).decode()


@pytest.mark.parametrize(
    "header",
    ["Bearer junk", "bearer ssk_not_a_real_token_000000", _basic("junk"), "Basic Zm9vOmJhcg==", "Basic !!!", "Bearer"],
)
def test_a_header_that_does_not_authenticate_stays_in_the_view(client, admin, alice, header):
    """Evaluation 56, G6-5: only a token that authenticates steps out of the
    view; junk left an HTML page answering as the admin, out of read-only."""
    _start(client, alice)
    page = client.get("/profile/", HTTP_AUTHORIZATION=header)
    assert BAR in page.content.decode()
    assert page.wsgi_request.user == alice  # read back: the viewed account answered
    assert page.wsgi_request.view_as is not None
    write = client.post("/profile/edit/", {"display_name": "nope"}, HTTP_AUTHORIZATION=header)
    assert write.wsgi_request.user == alice
    assert _viewing(client)


def test_a_revoked_or_expired_token_stays_in_the_view(client, admin, alice):
    revoked, raw_revoked = APIToken.create_token(user=admin, name="v48r", access_level="auth")
    revoked.revoke()
    expired, raw_expired = APIToken.create_token(user=admin, name="v48e", access_level="auth")
    APIToken.objects.filter(pk=expired.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    _start(client, alice)
    for raw in (raw_revoked, raw_expired):
        page = client.get("/profile/", HTTP_AUTHORIZATION=f"Bearer {raw}")
        assert page.wsgi_request.user == alice
        assert client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {raw}").status_code == 401


def test_a_live_token_steps_out_on_an_api_route_and_counts_one_use(client, admin, alice):
    token, raw = APIToken.create_token(user=admin, name="v48l", access_level="auth")
    _start(client, alice)
    me = client.get("/api/auth/me/", HTTP_AUTHORIZATION=_basic(raw))
    assert me.json()["username"] == admin.username
    assert me.wsgi_request.view_as is None
    token.refresh_from_db()
    assert token.request_count == 1  # view-as's check didn't count a use


# --- evaluation 56 H1-3/H1-4: a page never reads a token, so it stays in the view ----


def _limited_token(user, name):
    from django.contrib.auth.models import Group

    group, _ = Group.objects.get_or_create(name="v56-limited")
    user.groups.add(group)
    return APIToken.create_token(user=user, name=name, access_level="staff", groups=[group])


@pytest.mark.parametrize("kind", ["live", "limited", "other user's"])
def test_a_token_on_an_html_page_stays_in_the_view(client, admin, alice, kind):
    """A live token took an HTML page out of the view, and the page then answered
    as the admin's own session (the doc said "as the token's owner"), writes and
    all, even for a group-limited token REST refuses there (H1-3, H1-4)."""
    if kind == "live":
        raw = APIToken.create_token(user=admin, name="v56p", access_level="auth")[1]
    elif kind == "limited":
        raw = _limited_token(admin, "v56lim")[1]
    else:
        bob = User.objects.create_user("v56-bob", "b@example.com", "pw")
        raw = APIToken.create_token(user=bob, name="v56b", access_level="auth")[1]
    _start(client, alice)
    for header in (f"Bearer {raw}", _basic(raw)):
        page = client.get("/profile/", HTTP_AUTHORIZATION=header)
        assert page.wsgi_request.user == alice and page.wsgi_request.view_as is not None
        assert BAR in page.content.decode()
        write = client.post("/profile/edit/", {"display_name": "v56-escaped"}, HTTP_AUTHORIZATION=header)
        assert write.wsgi_request.user == alice
    # read back: nobody's display name was written
    from apps.profile.models import UserProfile

    assert not UserProfile.objects.filter(display_name="v56-escaped").exists()
    assert _viewing(client)


def test_a_limited_token_still_answers_as_itself_on_an_api_route_it_may_use(client, admin, alice):
    """The step-aside on API routes holds for a group-limited token too: the
    REST route asks the token's groups, not the view."""
    token, raw = _limited_token(admin, "v56lim-api")
    _start(client, alice)
    resp = client.get("/smallstack/api/dashboards/metrics/", HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert resp.wsgi_request.view_as is None
    # the token's groups grant nothing, so REST refuses it as the token, not as the view
    assert resp.status_code == 403 and "token's groups" in resp.json()["error"]["message"]


# --- T1-6: the middleware order is checked ------------------------------------------


def _check_ids():
    from apps.access.system_checks import check_view_as_middleware

    return [m.id for m in check_view_as_middleware(None)]


def test_the_shipped_middleware_order_passes_the_check():
    assert _check_ids() == []


def test_view_as_before_authentication_is_flagged(settings):
    mw = list(settings.MIDDLEWARE)
    mw.remove("apps.access.view_as.ViewAsMiddleware")
    auth = mw.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    mw.insert(auth, "apps.access.view_as.ViewAsMiddleware")
    with override_settings(MIDDLEWARE=mw):
        assert "access.W101" in _check_ids()


def test_trusted_proxy_after_view_as_is_flagged(settings):
    mw = list(settings.MIDDLEWARE)
    proxy = "apps.access.providers.proxy.TrustedProxyMiddleware"
    mw.insert(mw.index("apps.access.view_as.ViewAsMiddleware") + 1, proxy)
    with override_settings(MIDDLEWARE=mw):
        assert "access.W101" in _check_ids()
    mw.remove(proxy)
    mw.insert(mw.index("apps.access.view_as.ViewAsMiddleware"), proxy)
    with override_settings(MIDDLEWARE=mw):
        assert _check_ids() == []


def test_read_only_before_activity_or_missing_is_flagged(settings):
    mw = list(settings.MIDDLEWARE)
    mw.remove("apps.access.view_as.ViewAsReadOnlyMiddleware")
    with override_settings(MIDDLEWARE=mw):
        assert "access.W102" in _check_ids()


# --- T1-7: settings and the request log ---------------------------------------------


@override_settings(SMALLSTACK_VIEW_AS_ENABLED=False)
def test_view_as_can_be_turned_off(client, admin, alice):
    assert "turned off" in view_as.refusal(admin, alice)
    assert client.post(reverse("access:view_as", args=[alice.pk])).status_code == 403
    page = client.get(reverse("access:user_detail", args=[alice.pk])).content.decode()
    assert reverse("access:view_as", args=[alice.pk]) not in page


def test_turning_it_off_ends_a_view_in_progress(client, admin, alice):
    _start(client, alice)

    with override_settings(SMALLSTACK_VIEW_AS_ENABLED=False):
        client.get(reverse("profile"))

    assert not _viewing(client)
    assert _ended().get().detail["reason"] == "no longer allowed"


@override_settings(SMALLSTACK_VIEW_AS_MAX_MINUTES=5)
def test_the_time_box_is_a_setting(client, admin, alice):
    _start(client, alice)

    started = AccessEvent.objects.get(kind=Kind.VIEW_AS_STARTED)
    state = client.session[view_as.SESSION_KEY]
    length = view_as._when(state["until"]) - view_as._when(state["started"])
    assert started.detail["minutes"] == 5 and length == timedelta(minutes=5)


def test_the_request_log_marks_a_viewed_request(client, admin, alice):
    client.get(reverse("profile"))
    _start(client, alice)
    RequestLog.objects.all().delete()

    client.get(reverse("profile"))
    client.post(reverse("access:view_as_exit"))
    client.get(reverse("profile"))

    rows = list(RequestLog.objects.order_by("pk").values_list("user", "viewed_as"))
    assert rows[0] == (admin.pk, alice.pk)
    assert rows[-1] == (admin.pk, None)
