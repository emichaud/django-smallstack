"""View as: a superuser browses the site as another account sees it, read-only
(apps.access.view_as)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone

from apps.access import view_as
from apps.access.context import current_actor
from apps.access.models import AccessEvent
from apps.activity.models import RequestLog
from apps.notifications.models import Notification
from apps.notifications.services import notify

pytestmark = pytest.mark.django_db

User = get_user_model()
Kind = AccessEvent.Kind


@pytest.fixture
def admin(client):
    user = User.objects.create_superuser("va-admin", password="x")
    client.force_login(user)
    return user


@pytest.fixture
def alice():
    return User.objects.create_user("va-alice", password="x")


def _start(client, target):
    return client.post(reverse("access:view_as", args=[target.pk]))


def test_a_superuser_views_the_site_as_the_account(client, admin, alice):
    response = _start(client, alice)

    assert response.status_code == 302
    event = AccessEvent.objects.get(kind=Kind.VIEW_AS_STARTED)
    assert event.actor == admin and event.subject == alice
    # The staff pages are closed to Alice, so they are closed in her view, and
    # the bar says whose view it is on the refusal page too.
    page = client.get(reverse("access:index"))
    assert page.status_code == 403
    html = page.content.decode()
    assert "view-as-bar" in html and "va-alice" in html


def test_the_bar_shows_on_every_themed_page(client, admin, alice):
    _start(client, alice)

    html = client.get(reverse("profile")).content.decode()

    assert 'class="view-as-bar"' in html and reverse("access:view_as_exit") in html


def test_a_change_is_refused_and_nothing_changes(client, admin, alice):
    _start(client, alice)

    response = client.post(reverse("profile_edit"), {"first_name": "Mallory"}, HTTP_REFERER="http://testserver/")

    assert response.status_code == 302 and response["Location"] == "http://testserver/"
    alice.refresh_from_db()
    assert alice.first_name == ""


def test_a_change_from_htmx_or_the_api_is_refused_with_a_403(client, admin, alice):
    _start(client, alice)

    htmx = client.post(reverse("profile_edit"), HTTP_HX_REQUEST="true")
    api = client.post("/api/anything/", HTTP_ACCEPT="application/json")

    # No HX-Refresh: a page that posts as it loads would reload forever.
    assert htmx.status_code == 403 and "HX-Refresh" not in htmx
    assert not list(htmx.wsgi_request._messages)
    assert api.status_code == 403 and "read-only" in api.json()["detail"]


def test_a_page_that_writes_as_it_renders_is_rolled_back(client, admin, alice):
    notify([alice], title="Your profile changed", url=reverse("profile"))
    note = Notification.objects.get(recipient=alice)
    _start(client, alice)

    # Opening a notification's target marks it read on arrival, as Alice; in
    # the admin's view of her it must stay unread. (Her profile, not "/": a
    # project's home page may redirect.)
    response = client.get(f"{reverse('profile')}?_notification={note.pk}")

    assert response.status_code == 200
    note.refresh_from_db()
    assert note.read_at is None


def test_the_request_log_and_access_changes_name_the_admin(client, admin, alice):
    _start(client, alice)
    RequestLog.objects.all().delete()

    client.get(reverse("profile"))

    assert list(RequestLog.objects.values_list("user", flat=True)) == [admin.pk]


def test_current_actor_is_the_admin_while_viewing(rf, admin, alice):
    from apps.access.context import acting_as

    request = rf.get("/")
    request.user, request.real_user = alice, admin
    with acting_as(request, "web:/"):
        assert current_actor() == admin


def test_exit_ends_the_view_and_returns_to_where_it_started(client, admin, alice):
    start_page = reverse("access:user_detail", args=[alice.pk])
    client.post(reverse("access:view_as", args=[alice.pk]), HTTP_REFERER=f"http://testserver{start_page}")

    response = client.post(reverse("access:view_as_exit"))

    assert response.status_code == 302 and response["Location"] == f"http://testserver{start_page}"
    ended = AccessEvent.objects.get(kind=Kind.VIEW_AS_ENDED)
    assert ended.actor == admin and ended.subject == alice and ended.detail["reason"] == "exited"
    assert client.get(reverse("access:index")).status_code == 200  # the admin again


def test_the_view_ends_by_itself(client, admin, alice):
    _start(client, alice)
    session = client.session
    state = session[view_as.SESSION_KEY]
    state["until"] = (timezone.now() - timedelta(seconds=1)).isoformat()
    session[view_as.SESSION_KEY] = state
    session.save()

    assert client.get(reverse("access:index")).status_code == 200
    assert AccessEvent.objects.get(kind=Kind.VIEW_AS_ENDED).detail["reason"] == "expired"


def test_the_view_ends_when_the_admin_is_no_longer_a_superuser(client, admin, alice):
    _start(client, alice)
    User.objects.filter(pk=admin.pk).update(is_superuser=False, is_staff=True)

    client.get(reverse("profile"))

    assert AccessEvent.objects.get(kind=Kind.VIEW_AS_ENDED).detail["reason"] == "no longer allowed"
    assert view_as.SESSION_KEY not in client.session


def test_signing_out_ends_the_view_first(client, admin, alice):
    _start(client, alice)

    client.post(reverse("logout"))

    ended = AccessEvent.objects.get(kind=Kind.VIEW_AS_ENDED)
    assert ended.actor == admin and ended.detail["reason"] == "signed out"


@pytest.mark.parametrize(
    "who, why",
    [
        ("self", "your own account"),
        ("superuser", "superuser sees everything"),
        ("inactive", "deactivated"),
    ],
)
def test_who_can_be_viewed(client, admin, who, why):
    target = {
        "self": admin,
        "superuser": User.objects.create_superuser("va-root2", password="x"),
        "inactive": User.objects.create_user("va-gone", password="x", is_active=False),
    }[who]

    assert why in view_as.refusal(admin, target).lower()
    assert _start(client, target).status_code == 403
    assert not AccessEvent.objects.filter(kind=Kind.VIEW_AS_STARTED).exists()


def test_staff_who_are_not_superusers_cannot_view_as(client, alice):
    client.force_login(User.objects.create_user("va-staff", password="x", is_staff=True))

    assert _start(client, alice).status_code == 403


def test_the_button_shows_only_where_it_works(client, admin, alice):
    page = client.get(reverse("access:user_detail", args=[alice.pk])).content.decode()
    own = client.get(reverse("access:user_detail", args=[admin.pk])).content.decode()

    assert reverse("access:view_as", args=[alice.pk]) in page
    assert reverse("access:view_as", args=[admin.pk]) not in own


def test_the_event_reads_as_a_sentence(client, admin, alice):
    _start(client, alice)
    client.post(reverse("access:view_as_exit"))

    events = client.get(reverse("access:events") + "?kind=viewing").content.decode()

    assert "Viewing as started" in events and "Viewing as ended" in events


# --- No page writes in a view ---------------------------------------------------

#: Rows a request may write while viewing: the session, the request log, the
#: captured log lines, and the access events that start and end a view.
_ALLOWED = {"sessions.session", "activity.requestlog", "telemetry.logrecord", "access.accessevent"}


def _plain_paths() -> list[str]:
    """Every route that takes no arguments, as a path."""
    out: list[str] = []

    def walk(patterns, prefix=""):
        for p in patterns:
            route = str(p.pattern)
            if p.pattern.converters or "(?P" in route or "<" in route:
                continue
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + route.lstrip("^").rstrip("$"))
            elif isinstance(p, URLPattern):
                path = "/" + prefix + route.lstrip("^").rstrip("$")
                if "\\" not in path and "logout" not in path and "view-as" not in path:
                    out.append(path)

    walk(get_resolver().url_patterns)
    return sorted(set(out))


def _counts() -> dict[str, int]:
    return {
        m._meta.label_lower: m._default_manager.count()
        for m in django_apps.get_models()
        if m._meta.label_lower not in _ALLOWED and m._meta.managed and not m._meta.proxy
    }


@pytest.mark.parametrize("staff", [False, True], ids=["user", "staff"])
def test_no_page_writes_while_viewing(client, admin, staff):
    target = User.objects.create_user("va-walk", password="x", is_staff=staff)
    _start(client, target)
    paths = _plain_paths()
    assert len(paths) > 50  # the walk reaches the site, not a handful of routes
    before = _counts()

    for path in paths:
        client.get(path)

    after = _counts()
    assert {k: (before[k], after[k]) for k in before if before[k] != after[k]} == {}
