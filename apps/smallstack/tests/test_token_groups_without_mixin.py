"""A User model without TokenLimitedUserMixin (evaluation 56, T4-3), and the
token pages' permission list in one form (T4-14)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from apps.mcp.auth import authenticate as mcp_authenticate
from apps.smallstack import checks, token_groups
from apps.smallstack.models import APIToken
from apps.tokenmgr.forms import offered_groups

from .test_token_groups import bearer, limited, make_group, root  # noqa: F401

pytestmark = pytest.mark.django_db

JOB = "scheduler.view_scheduledjob"


class PlainUser:
    """Stands in for a project's own User model, without the mixin."""

    is_superuser = True
    is_active = True
    is_authenticated = True
    is_staff = True


def test_groups_refusal_names_the_mixin():
    refusal = token_groups.groups_refusal(PlainUser(), [Group(name="g")], "staff")
    assert refusal == token_groups.NO_MIXIN
    assert "TokenLimitedUserMixin" in refusal


def test_mint_is_refused_without_the_mixin(root, monkeypatch):  # noqa: F811
    group = make_group("Jobs", JOB)
    monkeypatch.setattr(token_groups, "TokenLimitedUserMixin", PlainUser)  # root is no PlainUser
    with pytest.raises(ValueError, match="TokenLimitedUserMixin"):
        APIToken.create_token(user=root, name="t", access_level="staff", groups=[group])
    with pytest.raises(CommandError, match="TokenLimitedUserMixin"):
        call_command("create_api_token", root.username, "--name", "cli", "--group", group.name)
    assert not APIToken.objects.filter(user=root, group_limited=True).exists()


def test_the_token_page_offers_no_groups_without_the_mixin(root):  # noqa: F811
    make_group("Jobs", JOB)
    assert offered_groups(root).exists()
    assert not offered_groups(SimpleNamespace(is_authenticated=True, is_superuser=True, is_active=True)).exists()


def test_a_token_minted_earlier_says_why_it_is_refused(root, monkeypatch):  # noqa: F811
    _, raw = limited(root, make_group("Jobs", JOB))
    monkeypatch.setattr(token_groups, "apply", lambda token: False)  # what a model without the mixin gives
    resp = Client().get("/smallstack/api/blog/posts/", **bearer(raw))
    assert resp.status_code == 401
    assert resp.json()["code"] == "token_limited"
    assert "TokenLimitedUserMixin" in resp.json()["errors"]["__all__"][0]
    request = SimpleNamespace(META={"HTTP_AUTHORIZATION": f"Bearer {raw}"})
    assert mcp_authenticate(request)[2] == "token_limited_unsupported"


def test_system_check_warns_without_the_mixin(monkeypatch):
    assert not [w for w in checks.check_user_model_can_limit_tokens(None) if w.id == "smallstack.W005"]
    monkeypatch.setattr(token_groups, "TokenLimitedUserMixin", PlainUser)
    warnings = checks.check_user_model_can_limit_tokens(None)
    assert [w.id for w in warnings] == ["smallstack.W005"]


# --- T4-14 --------------------------------------------------------------------------


def test_custom_permissions_read_in_the_short_form(root):  # noqa: F811
    group = make_group("Attest", "access.view_accessreview", "access.sign_accessreview")
    lines = token_groups.describe(root, [group], "staff")
    review = next(line for line in lines if line.app == "access" and "review" in line.label)
    assert review.actions == ("view", "sign")


def test_the_token_page_says_why_it_offers_no_groups(root, monkeypatch):  # noqa: F811
    """G2-4: a user in groups was told "You aren't in any groups"."""
    from apps.tokenmgr import forms as token_forms

    root.groups.add(make_group("Jobs", JOB))
    monkeypatch.setattr(token_forms, "TokenLimitedUserMixin", PlainUser)  # root is no PlainUser
    web = Client(SERVER_NAME="localhost")
    web.force_login(root)
    page = web.get("/smallstack/tokens/create/").content.decode()
    assert "aren't in any groups" not in page
    assert "TokenLimitedUserMixin" in page
    # With the mixin, someone in no groups still hears that.
    monkeypatch.undo()
    from django.contrib.auth import get_user_model

    loner = get_user_model().objects.create_user("c4_loner", password="x")
    web.force_login(loner)
    assert "aren't in any groups" in web.get("/smallstack/tokens/create/").content.decode()
