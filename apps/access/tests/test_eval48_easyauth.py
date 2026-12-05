"""Eval 48, coder A: Easy Auth fails closed on a broken principal (T2-5),
re-checks the identity on a cached hit (T2-2), never links by the mutable
email claim (G1-2), and ``manage.py check`` says when the setting and the
middleware don't go together."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied

from apps.access import registry, system_checks
from apps.access.models import AccessEvent, DirectoryIdentity
from apps.access.providers import easyauth
from apps.access.providers.easyauth import InvalidPrincipal, principal
from apps.access.registry import register_group, sync_groups

from .test_easyauth import OID, SAM, encode, request, run

pytestmark = pytest.mark.django_db

User = get_user_model()
OID_CLAIM = "http://schemas.microsoft.com/identity/claims/objectidentifier"


@pytest.fixture
def trusted(settings):
    settings.SMALLSTACK_EASYAUTH_TRUSTED = True


@pytest.fixture
def ops_group(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})
    register_group("Ops team", permissions=["auth.view_group"], app_label="tests", directory_role="Ops.Team")
    sync_groups(source="test")


def _with_session_user(req: Any) -> Any:
    n = User.objects.filter(username__startswith="e48_breakglass").count()
    req.user = User.objects.create_user(f"e48_breakglass{n}", password="p", is_staff=True, is_superuser=True)
    return req


@pytest.mark.parametrize(
    "build",
    [
        lambda: request(raw="not base64 json!"),
        lambda: request(raw=base64.b64encode(b"[1, 2]").decode()),
        lambda: request(claims=SAM, idp="google"),
        lambda: request(claims=SAM, oid=None),  # no object id anywhere
        lambda: request(claims=[(OID_CLAIM, "someone-else"), ("roles", "Ops.Team")]),  # id header disagrees
    ],
    ids=["junk", "not-an-object", "other-idp", "no-oid", "oid-mismatch"],
)
def test_a_broken_principal_is_403_never_the_session_user(trusted, ops_group, build):
    """T2-5: before, these fell through as 'anonymous', so a request that also
    carried a local (break-glass) session ran as that session's user."""
    req = _with_session_user(build())
    with pytest.raises(PermissionDenied):
        run(req)
    with pytest.raises(InvalidPrincipal):
        principal(build(), strict=True)


def test_on_a_public_path_a_refused_principal_is_anonymous_not_the_session_user(trusted, ops_group):
    seen = run(_with_session_user(request("/health/", raw="junk")))
    assert not seen.is_authenticated
    seen = run(_with_session_user(request("/status/", claims=[("roles", "Other.Role")])))
    assert not seen.is_authenticated


def test_an_unlinked_identity_is_looked_at_again_inside_the_resync_window(trusted, ops_group):
    """T2-2: deleting the identity (the advice directory_reachable_superuser
    gives) takes effect on the next request, not after 300 seconds."""
    session = SessionStore()
    first = run(request(claims=SAM, session=session))
    DirectoryIdentity.objects.filter(provider="entra", subject=OID).delete()
    again = run(request(claims=SAM, session=session))
    assert again.pk != first.pk  # re-resolved: a new account for the subject, not the old one


def test_a_role_no_longer_recognised_is_refused_inside_the_resync_window(trusted, ops_group):
    from apps.access.models import ManagedGroup

    session = SessionStore()
    run(request(claims=SAM, session=session))
    ManagedGroup.objects.filter(directory_role="Ops.Team").update(directory_role=None)
    with pytest.raises(PermissionDenied):
        run(request(claims=SAM, session=session))


def test_the_email_claim_never_links_an_existing_account(trusted, ops_group, settings):
    """G1-2: even with linking on and a pre-provisioned account holding the
    address, the Easy Auth principal gets an account of its own."""
    settings.SMALLSTACK_DIRECTORY_LINK_BY_EMAIL = True
    invited = User.objects.create_user("e48_invited", email="sam@example.com")  # no password
    user = run(request(claims=SAM))
    assert user.pk != invited.pk and user.email is None  # the address stays with the account that had it
    assert not AccessEvent.objects.filter(kind=AccessEvent.Kind.IDENTITY_LINKED).exists()


def test_a_new_account_takes_the_email_claim(trusted, ops_group):
    user = run(request(claims=SAM))
    assert user.email == "sam@example.com"


# --- manage.py check ----------------------------------------------------------------

AUTH = system_checks.AUTH_MIDDLEWARE
EASY = system_checks.EASYAUTH_MIDDLEWARE
VIEW_AS = "apps.access.view_as.ViewAsMiddleware"


def _ids(settings: Any, middleware: list[str], trusted: bool) -> list[str]:
    settings.MIDDLEWARE = middleware
    settings.SMALLSTACK_EASYAUTH_TRUSTED = trusted
    return [m.id for m in system_checks.check_easyauth_middleware()]


def test_check_trusted_without_the_middleware(settings):
    assert _ids(settings, [AUTH, VIEW_AS], True) == ["access.W010"]


def test_check_the_middleware_out_of_place(settings):
    assert _ids(settings, [AUTH, VIEW_AS, EASY], True) == ["access.W011"]
    assert _ids(settings, [EASY, AUTH], True) == ["access.W011"]


def test_check_the_middleware_without_trust_and_the_right_setup(settings):
    assert _ids(settings, [AUTH, EASY, VIEW_AS], False) == ["access.I010"]
    assert _ids(settings, [AUTH, EASY, VIEW_AS], True) == []
    assert _ids(settings, [AUTH, VIEW_AS], False) == []


def test_principal_reader_stays_lenient_by_default(trusted):
    """Callers of principal() without strict keep the None they had."""
    assert principal(request(raw="junk")) is None
    assert easyauth.principal(request(claims=SAM)) is not None
    assert encode(SAM)
