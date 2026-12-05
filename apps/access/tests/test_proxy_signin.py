"""TrustedProxyMiddleware, provider-neutral: it fails closed on a principal
that can't be read (eval 48 T2-5), re-checks the identity on a cached hit
(T2-2), never links by the email a proxy forwards (G1-2), and ``manage.py
check`` says when the setting, the reader and the middleware don't go
together. Also the plain-headers preset reader."""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory

from apps.access import registry, system_checks
from apps.access.models import AccessEvent, DirectoryIdentity, ManagedGroup
from apps.access.providers.headers import read_principal as read_headers
from apps.access.providers.proxy import InvalidPrincipal, Principal, TrustedProxyMiddleware
from apps.access.registry import register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()
HERE = "apps.access.tests.test_proxy_signin"
HEADERS = "apps.access.providers.headers.read_principal"


# A reader for the middleware tests: the principal is whatever the test puts
# on the request, so the middleware's rules are tested apart from any header shape.
def fake_reader(request: Any) -> Principal | None:
    found = getattr(request, "_principal", None)
    if isinstance(found, Exception):
        raise found
    return found


@pytest.fixture
def proxy_on(settings):
    settings.SMALLSTACK_DIRECTORY_PROXY_TRUSTED = True
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = f"{HERE}.fake_reader"


@pytest.fixture
def ops_group(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})
    register_group("Ops team", permissions=["auth.view_group"], app_label="tests", directory_role="Ops.Team")
    sync_groups(source="test")


SAM = Principal(provider="okta", subject="sub-sam", roles=["Ops.Team"], name="Sam Ops", email="sam@example.com")


def request(path: str = "/x/", found: Any = None, *, session: SessionStore | None = None, **headers: str) -> Any:
    req = RequestFactory().get(path, **headers)
    req._principal = found
    req.user = AnonymousUser()
    req.session = session if session is not None else SessionStore()
    return req


def run(req: Any) -> Any:
    seen: dict[str, Any] = {}

    def view(r: Any) -> HttpResponse:
        seen["user"] = r.user
        return HttpResponse("ok")

    TrustedProxyMiddleware(view)(req)
    return seen.get("user")


def with_session_user(req: Any) -> Any:
    n = User.objects.filter(username__startswith="e48_breakglass").count()
    req.user = User.objects.create_user(f"e48_breakglass{n}", password="p", is_staff=True, is_superuser=True)
    return req


# --- the middleware --------------------------------------------------------------


def test_off_unless_trusted(settings, ops_group):
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = f"{HERE}.fake_reader"
    assert not run(request(found=SAM)).is_authenticated
    assert not DirectoryIdentity.objects.exists()


def test_a_principal_signs_in_by_subject(proxy_on, ops_group):
    user = run(request(found=SAM))
    assert user.is_authenticated and user.email == "sam@example.com"
    assert user.groups.filter(name="Ops team").exists()
    assert DirectoryIdentity.objects.get(provider="okta", subject="sub-sam").user == user


def test_no_principal_goes_on_as_the_session_says(proxy_on, ops_group):
    req = with_session_user(request())
    assert run(req) == req.user  # break-glass works where the proxy lets a request through


def test_an_unreadable_principal_is_403_never_the_session_user(proxy_on, ops_group):
    """T2-5: before, a broken principal fell through as 'anonymous', so a
    request that also carried a local (break-glass) session ran as that user."""
    with pytest.raises(PermissionDenied):
        run(with_session_user(request(found=InvalidPrincipal("broken"))))


def test_on_a_public_path_a_refused_principal_is_anonymous_not_the_session_user(proxy_on, ops_group):
    assert not run(with_session_user(request("/health/", found=InvalidPrincipal("broken")))).is_authenticated
    refused = Principal(provider="okta", subject="sub-x", roles=["Other.Role"])
    assert not run(with_session_user(request("/status/", found=refused))).is_authenticated


def test_a_refused_principal_is_403_and_creates_nobody(proxy_on, ops_group):
    before = User.objects.count()
    for roles in (["Other.Role"], None):
        with pytest.raises(PermissionDenied):
            run(with_session_user(request(found=Principal(provider="okta", subject="sub-y", roles=roles))))
    assert User.objects.count() == before + 2  # only the two break-glass session users


def test_the_principal_is_never_written_into_the_login_session(proxy_on, ops_group):
    session = SessionStore()
    run(request(found=SAM, session=session))
    assert "_auth_user_id" not in session
    assert not run(request(session=session)).is_authenticated


def test_an_unlinked_identity_is_looked_at_again_inside_the_resync_window(proxy_on, ops_group):
    """T2-2: deleting the identity (the advice directory_reachable_superuser
    gives) takes effect on the next request, not after 300 seconds."""
    session = SessionStore()
    first = run(request(found=SAM, session=session))
    DirectoryIdentity.objects.filter(provider="okta", subject="sub-sam").delete()
    again = run(request(found=SAM, session=session))
    assert again.pk != first.pk  # re-resolved: a new account for the subject, not the old one


def test_a_role_no_longer_recognised_is_refused_inside_the_resync_window(proxy_on, ops_group):
    session = SessionStore()
    run(request(found=SAM, session=session))
    ManagedGroup.objects.filter(directory_role="Ops.Team").update(directory_role=None)
    with pytest.raises(PermissionDenied):
        run(request(found=SAM, session=session))


def test_the_email_never_links_an_existing_account(proxy_on, ops_group, settings):
    """G1-2: even with linking on and a pre-provisioned account holding the
    address, the proxy's principal gets an account of its own."""
    settings.SMALLSTACK_DIRECTORY_LINK_BY_EMAIL = True
    invited = User.objects.create_user("e48_invited", email="sam@example.com")  # no password
    user = run(request(found=SAM))
    assert user.pk != invited.pk and user.email is None  # the address stays with the account that had it
    assert not AccessEvent.objects.filter(kind=AccessEvent.Kind.IDENTITY_LINKED).exists()


def test_trusted_without_a_reader_fails_closed(settings, ops_group):
    settings.SMALLSTACK_DIRECTORY_PROXY_TRUSTED = True
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = ""
    with pytest.raises(ImproperlyConfigured):
        run(request(found=SAM))


# --- the plain-headers preset --------------------------------------------------------


def test_headers_reader_reads_the_configured_headers(settings):
    settings.SMALLSTACK_DIRECTORY_HEADER_PROVIDER = "Okta"
    p = read_headers(
        request(
            HTTP_X_FORWARDED_USER=" 00u1abc ",
            HTTP_X_FORWARDED_GROUPS="Ops.Team, Blog.Editors,,Ops.Team",
            HTTP_X_FORWARDED_EMAIL="sam@example.com",
        )
    )
    assert (p.provider, p.subject, p.email) == ("okta", "00u1abc", "sam@example.com")
    assert p.roles == ["Ops.Team", "Blog.Editors"]


def test_headers_reader_missing_and_empty_roles(settings):
    assert read_headers(request(HTTP_X_FORWARDED_USER="u1")).roles is None  # claim missing
    assert read_headers(request(HTTP_X_FORWARDED_USER="u1", HTTP_X_FORWARDED_GROUPS="")).roles == []
    assert read_headers(request()) is None  # no principal: anonymous
    with pytest.raises(InvalidPrincipal):
        read_headers(request(HTTP_X_FORWARDED_GROUPS="Ops.Team"))  # roles without a subject
    with pytest.raises(InvalidPrincipal):
        read_headers(request(HTTP_X_FORWARDED_USER="", HTTP_X_FORWARDED_GROUPS="Ops.Team"))


def test_headers_reader_custom_names_and_separator(settings):
    settings.SMALLSTACK_DIRECTORY_HEADER_SUBJECT = "Remote-User"
    settings.SMALLSTACK_DIRECTORY_HEADER_ROLES = "Remote-Groups"
    settings.SMALLSTACK_DIRECTORY_HEADER_ROLES_SEPARATOR = ";"
    settings.SMALLSTACK_DIRECTORY_HEADER_NAME = "Remote-Name"
    p = read_headers(request(HTTP_REMOTE_USER="u2", HTTP_REMOTE_GROUPS="A.B;C.D", HTTP_REMOTE_NAME="Ann"))
    assert (p.subject, p.roles, p.name) == ("u2", ["A.B", "C.D"], "Ann")


def test_headers_preset_through_the_middleware(settings, ops_group):
    settings.SMALLSTACK_DIRECTORY_PROXY_TRUSTED = True
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = HEADERS
    settings.SMALLSTACK_DIRECTORY_HEADER_PROVIDER = "pomerium"
    user = run(request(HTTP_X_FORWARDED_USER="pm-1", HTTP_X_FORWARDED_GROUPS="Ops.Team"))
    assert DirectoryIdentity.objects.get(provider="pomerium", subject="pm-1").user == user
    with pytest.raises(PermissionDenied):
        run(with_session_user(request(HTTP_X_FORWARDED_GROUPS="Ops.Team")))


# --- manage.py check ----------------------------------------------------------------

AUTH = system_checks.AUTH_MIDDLEWARE
PROXY = system_checks.PROXY_MIDDLEWARE
VIEW_AS = "apps.access.view_as.ViewAsMiddleware"


def _ids(settings: Any, middleware: list[str], trusted: bool, reader: str = HEADERS) -> list[str]:
    settings.MIDDLEWARE = middleware
    settings.SMALLSTACK_DIRECTORY_PROXY_TRUSTED = trusted
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = reader
    return [m.id for m in system_checks.check_trusted_proxy()]


def test_check_trusted_without_the_middleware(settings):
    assert _ids(settings, [AUTH, VIEW_AS], True) == ["access.W010"]


def test_check_trusted_without_a_usable_reader(settings):
    assert _ids(settings, [AUTH, PROXY, VIEW_AS], True, reader="") == ["access.E002"]
    assert _ids(settings, [AUTH, PROXY, VIEW_AS], True, reader="apps.access.nope.read") == ["access.E003"]
    assert _ids(settings, [AUTH, PROXY, VIEW_AS], True, reader="apps.access.providers.proxy.SESSION_KEY") == [
        "access.E003"
    ]


def test_check_the_middleware_out_of_place(settings):
    assert _ids(settings, [AUTH, VIEW_AS, PROXY], True) == ["access.W011"]
    assert _ids(settings, [PROXY, AUTH], True) == ["access.W011"]


def test_check_the_middleware_without_trust_and_the_right_setup(settings):
    assert _ids(settings, [AUTH, PROXY, VIEW_AS], False) == ["access.I010"]
    assert _ids(settings, [AUTH, PROXY, VIEW_AS], True) == []
    assert _ids(settings, [AUTH, VIEW_AS], False, reader="") == []


def test_the_proxy_refusals_say_why_on_the_403_page(proxy_on, ops_group):
    """Eval 48 G3-1: a directory user can tell "no role" from "couldn't be read"
    (the refusals are ``Refusal``s, which the 403 page shows)."""
    from apps.smallstack.error_views import permission_denied
    from apps.smallstack.exceptions import Refusal

    norole = Principal(provider="okta", subject="sub-nobody", roles=["Not.A.Role"], name="No Body")
    for found, says in ((norole, "no role in this application"), (InvalidPrincipal("bad"), "couldn't be read")):
        req = request(found=found)
        with pytest.raises(Refusal) as refused:
            run(req)
        assert says in permission_denied(req, refused.value).content.decode().replace("&#x27;", "'")
