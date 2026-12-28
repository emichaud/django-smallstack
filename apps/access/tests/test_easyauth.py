"""The Easy Auth preset reader (apps.access.providers.easyauth.read_principal)
and the trusted-proxy middleware end to end with it.

Every Azure downstream wrote the same reader from the skill: decode
X-MS-CLIENT-PRINCIPAL, find the role claim under its v1 or v2 type, keep a
missing claim ``None``. It ships as a preset for TrustedProxyMiddleware, which
is off unless SMALLSTACK_DIRECTORY_PROXY_TRUSTED is on (the headers are
forgeable anywhere Easy Auth doesn't front the app), fails closed and doesn't
write on every request.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from apps.access import directory, registry
from apps.access.models import DirectoryIdentity
from apps.access.providers import proxy
from apps.access.providers.easyauth import read_principal
from apps.access.providers.proxy import InvalidPrincipal, TrustedProxyMiddleware
from apps.access.registry import register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()
OID = "11111111-2222-3333-4444-555555555555"
ROLE_URI = "http://schemas.microsoft.com/ws/2008/06/identity/claims/role"


READER = "apps.access.providers.easyauth.read_principal"


@pytest.fixture
def trusted(settings):
    settings.SMALLSTACK_DIRECTORY_PROXY_TRUSTED = True
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = READER


@pytest.fixture(autouse=True)
def reader(settings):
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = READER


def principal(req):
    """The reader, with an unreadable principal as ``None`` for the reading tests."""
    try:
        return read_principal(req)
    except InvalidPrincipal:
        return None


@pytest.fixture
def ops_group(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})
    register_group("Ops team", permissions=["auth.view_group"], app_label="tests", directory_role="Ops.Team")
    sync_groups(source="test")


def encode(claims: list[tuple[str, str]], **extra: Any) -> str:
    body = {"auth_typ": "aad", "claims": [{"typ": t, "val": v} for t, v in claims], **extra}
    return base64.b64encode(json.dumps(body).encode()).decode()


def request(
    path: str = "/x/",
    *,
    claims: list[tuple[str, str]] | None = None,
    oid: str | None = OID,
    idp: str = "aad",
    raw: str | None = None,
    session: SessionStore | None = None,
    **extra: Any,
):
    headers: dict[str, str] = {}
    if raw is not None or claims is not None:
        headers["HTTP_X_MS_CLIENT_PRINCIPAL"] = raw if raw is not None else encode(claims or [], **extra)
    if oid is not None:
        headers["HTTP_X_MS_CLIENT_PRINCIPAL_ID"] = oid
    if idp:
        headers["HTTP_X_MS_CLIENT_PRINCIPAL_IDP"] = idp
    req = RequestFactory().get(path, **headers)
    req.user = AnonymousUser()
    req.session = session if session is not None else SessionStore()
    return req


SAM = [("name", "Sam Ops"), ("preferred_username", "sam@example.com"), ("roles", "Ops.Team")]


# --- reading the principal --------------------------------------------------------


def test_the_headers_are_ignored_unless_trusted(ops_group):
    assert not run(request(claims=SAM)).is_authenticated
    assert not DirectoryIdentity.objects.exists()


def test_it_reads_subject_roles_email_and_name(trusted):
    p = principal(request(claims=SAM + [("roles", "Other.Role")]))
    assert p is not None
    assert (p.provider, p.subject, p.roles, p.email, p.name) == (
        "entra",
        OID,
        ["Ops.Team", "Other.Role"],
        "sam@example.com",
        "Sam Ops",
    )


def test_v1_role_claims_and_a_named_role_type_are_read(trusted):
    assert principal(request(claims=[(ROLE_URI, "Ops.Team")])).roles == ["Ops.Team"]
    custom = principal(request(claims=[("custom/role", "Ops.Team")], role_typ="custom/role"))
    assert custom.roles == ["Ops.Team"]


def test_no_role_claim_is_none_not_empty(trusted):
    assert principal(request(claims=[("name", "Sam")])).roles is None


def test_the_subject_falls_back_to_the_oid_claim_and_a_mismatch_is_invalid(trusted):
    oid_claim = "http://schemas.microsoft.com/identity/claims/objectidentifier"
    assert read_principal(request(claims=[(oid_claim, OID)], oid=None)).subject == OID
    with pytest.raises(InvalidPrincipal, match="disagree"):
        read_principal(request(claims=[(oid_claim, "someone-else")]))
    with pytest.raises(InvalidPrincipal, match="no object id"):
        read_principal(request(claims=SAM, oid=None))


def test_another_provider_or_a_broken_header_is_invalid_not_anonymous(trusted):
    for req in (
        request(claims=SAM, idp="google"),
        request(raw="not base64 json!"),
        request(raw=base64.b64encode(b"[1, 2]").decode()),
        request(),  # an id header and no principal
    ):
        with pytest.raises(InvalidPrincipal):
            read_principal(req)
    assert read_principal(request(oid=None)) is None  # Easy Auth let an anonymous request through


def test_unpadded_base64_decodes(trusted):
    raw = encode(SAM).rstrip("=")
    assert principal(request(raw=raw)).subject == OID


# --- the middleware ---------------------------------------------------------------


def run(req) -> Any:
    seen: dict[str, Any] = {}

    def view(r):
        seen["user"] = r.user
        return HttpResponse("ok")

    TrustedProxyMiddleware(view)(req)
    return seen.get("user")


def test_a_recognised_role_signs_in_and_syncs(trusted, ops_group):
    user = run(request(claims=SAM))
    assert user.is_authenticated and user.email == "sam@example.com"
    assert user.groups.filter(name="Ops team").exists()
    assert DirectoryIdentity.objects.get(provider="entra", subject=OID).user == user


def test_no_recognised_role_is_refused_and_creates_nobody(trusted, ops_group):
    before = User.objects.count()
    with pytest.raises(PermissionDenied):
        run(request(claims=[("roles", "Other.Role")]))
    with pytest.raises(PermissionDenied):
        run(request(claims=[("name", "No roles claim")]))
    assert User.objects.count() == before


def test_public_paths_and_requests_without_a_principal_go_through(trusted, ops_group):
    assert not run(request("/health/", claims=[("roles", "Other.Role")])).is_authenticated
    assert not run(request(oid=None)).is_authenticated


def test_untrusted_headers_sign_in_nobody(ops_group):
    assert not run(request(claims=SAM)).is_authenticated
    assert not DirectoryIdentity.objects.exists()


def test_a_deactivated_account_is_refused(trusted, ops_group):
    user = run(request(claims=SAM))
    User.objects.filter(pk=user.pk).update(is_active=False)
    session = SessionStore()
    with pytest.raises(PermissionDenied):
        run(request(claims=SAM, session=session))
    # Even with a remembered sync for the same claim.
    session[proxy.SESSION_KEY] = {
        "fingerprint": read_principal(request(claims=SAM)).fingerprint(),
        "user": user.pk,
        "at": 9e18,
    }
    with pytest.raises(PermissionDenied):
        run(request(claims=SAM, session=session))


def test_an_unchanged_claim_skips_the_sync_and_a_changed_one_doesnt(trusted, ops_group, monkeypatch):
    calls: list[Any] = []
    real = directory.sign_in_or_refuse

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(directory, "sign_in_or_refuse", counting)
    session = SessionStore()
    first = run(request(claims=SAM, session=session))
    again = run(request(claims=SAM, session=session))
    assert first == again and len(calls) == 1
    with pytest.raises(PermissionDenied):  # IT moved them to a role this app doesn't know
        run(request(claims=[("roles", "Other.Role")], session=session))
    assert len(calls) == 2
    assert not User.objects.get(pk=first.pk).groups.filter(name="Ops team").exists()


def test_resync_seconds_zero_syncs_every_request(trusted, ops_group, monkeypatch, settings):
    settings.SMALLSTACK_DIRECTORY_PROXY_RESYNC_SECONDS = 0
    calls: list[Any] = []
    real = directory.sign_in_or_refuse
    monkeypatch.setattr(directory, "sign_in_or_refuse", lambda *a, **k: calls.append(a) or real(*a, **k))
    session = SessionStore()
    run(request(claims=SAM, session=session))
    run(request(claims=SAM, session=session))
    assert len(calls) == 2


def test_the_principal_wins_over_a_session_user(trusted, ops_group):
    local = User.objects.create_user("local-admin", password="p", is_staff=True)
    req = request(claims=SAM)
    req.user = local
    assert run(req).email == "sam@example.com"


def test_the_themed_403_answers_a_refusal(client, settings, ops_group, trusted):
    settings.MIDDLEWARE = [
        *settings.MIDDLEWARE[
            : settings.MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1
        ],
        "apps.access.providers.proxy.TrustedProxyMiddleware",
        *settings.MIDDLEWARE[
            settings.MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1 :
        ],
    ]
    headers = {
        "HTTP_X_MS_CLIENT_PRINCIPAL": encode([("roles", "Other.Role")]),
        "HTTP_X_MS_CLIENT_PRINCIPAL_ID": OID,
        "HTTP_X_MS_CLIENT_PRINCIPAL_IDP": "aad",
    }
    assert client.get("/smallstack/", **headers).status_code == 403
    signed_in = {**headers, "HTTP_X_MS_CLIENT_PRINCIPAL": encode(SAM)}
    # A page every signed-in account may open; a project's "/" may redirect.
    assert client.get(reverse("profile"), **signed_in).status_code == 200


# --- sign_in_or_refuse --------------------------------------------------------------


def test_sign_in_or_refuse_refuses_a_deactivated_account(ops_group):
    identity = directory.sign_in_or_refuse("entra", OID, ["Ops.Team"])
    assert identity is not None
    User.objects.filter(pk=identity.user.pk).update(is_active=False)
    assert directory.sign_in_or_refuse("entra", OID, ["Ops.Team"]) is None


# --- evaluation 56, T1-10: the provider's name becomes the display name -------------


def test_a_new_directory_account_takes_the_providers_name_as_its_display_name(trusted, ops_group):
    user = run(request(claims=SAM))
    assert user.is_authenticated
    user.refresh_from_db()
    assert user.profile.display_name == "Sam Ops"  # read back, not the username (its email)
    assert user.profile.get_display_name() == "Sam Ops"


def test_a_display_name_is_set_only_when_empty_and_only_at_first_sight(trusted, ops_group):
    user = run(request(claims=SAM))
    renamed = [("name", "Samuel Renamed"), ("preferred_username", "sam@example.com"), ("roles", "Ops.Team")]
    run(request(claims=renamed))
    user.profile.refresh_from_db()
    assert user.profile.display_name == "Sam Ops"


def test_a_linked_account_keeps_the_display_name_its_owner_set(settings):
    settings.SMALLSTACK_DIRECTORY_LINK_BY_EMAIL = True
    owner = User.objects.create_user("pre-sam", email="sam@example.com", password=None)
    owner.profile.display_name = "Chosen Name"
    owner.profile.save()
    identity = directory.resolve_identity("entra", OID, email="sam@example.com", name="Sam Ops")
    assert identity.user == owner
    owner.profile.refresh_from_db()
    assert owner.profile.display_name == "Chosen Name"


def test_a_provider_without_a_name_leaves_it_empty():
    identity = directory.resolve_identity("entra", "no-name-subject", email="nn@example.com")
    identity.user.profile.refresh_from_db()
    assert identity.user.profile.display_name == ""


def test_the_topbar_shows_the_display_name_not_the_email_username(client, trusted, ops_group):
    user = run(request(claims=SAM))
    client.force_login(user)
    page = client.get("/profile/").content.decode()
    assert '<span class="user-name">Sam Ops</span>' in page
    assert f'<span class="user-name">{user.username}</span>' not in page


def test_the_first_page_after_the_sign_in_that_creates_the_account_shows_the_name(client, trusted, ops_group, settings):
    """Evaluation 56, H1-6: the page the creating sign-in rendered still showed
    the email username (the profile cached on the user, made by the post_save
    signal, had the empty name); only the next request showed the name. Driven
    through the real middleware stack, with the proxy middleware where the docs
    put it (after AuthenticationMiddleware)."""
    auth = "django.contrib.auth.middleware.AuthenticationMiddleware"
    proxy_mw = "apps.access.providers.proxy.TrustedProxyMiddleware"
    at = settings.MIDDLEWARE.index(auth) + 1
    settings.MIDDLEWARE = [*settings.MIDDLEWARE[:at], proxy_mw, *settings.MIDDLEWARE[at:]]
    name = "Sam <b>Ops</b> Ünï"
    claims = [("name", name), ("preferred_username", "sam@example.com"), ("roles", "Ops.Team")]
    headers = {
        "HTTP_X_MS_CLIENT_PRINCIPAL": encode(claims),
        "HTTP_X_MS_CLIENT_PRINCIPAL_ID": OID,
        "HTTP_X_MS_CLIENT_PRINCIPAL_IDP": "aad",
    }
    assert not DirectoryIdentity.objects.exists()
    page = client.get("/profile/", **headers)
    assert page.status_code == 200
    html = page.content.decode()
    assert '<span class="user-name">Sam &lt;b&gt;Ops&lt;/b&gt; Ünï</span>' in html  # escaped, on the first page
    assert '<span class="user-name">sam@example.com</span>' not in html
    assert DirectoryIdentity.objects.get().user.profile.display_name == name  # read back
