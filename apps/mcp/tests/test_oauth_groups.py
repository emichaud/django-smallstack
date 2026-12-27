"""Limiting an OAuth connection to groups on the consent page."""

from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client

from apps.mcp.forms import ConsentForm, consent_groups
from apps.mcp.models import OAuthAuthorizationCode
from apps.smallstack.models import APIToken
from apps.smallstack.tests.test_token_groups import acting, rpc, tool_names

pytestmark = pytest.mark.django_db
User = get_user_model()

VERIFIER = "v" * 64
URL = "/mcp/oauth/authorize"


def params(scope: str = "read write", **extra):
    digest = hashlib.sha256(VERIFIER.encode()).digest()
    return {
        "client_id": "mcp_x",
        "redirect_uri": "https://claude.ai/cb",
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "state": "s1",
        "scope": scope,
        **extra,
    }


def allow(client: Client, scope: str = "read write", **extra):
    return client.post(URL, params(scope, decision="allow", **extra))


def exchange(response) -> str:
    code = parse_qs(urlparse(response["Location"]).query)["code"][0]
    body = {"grant_type": "authorization_code", "code": code, "code_verifier": VERIFIER, "client_id": "mcp_x"}
    return Client().post("/mcp/oauth/token", body).json()["access_token"]


def signed_in(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def readers():
    group = Group.objects.create(name="Hook readers")
    group.permissions.set(Permission.objects.filter(codename="view_webhookendpoint"))
    assert group.permissions.count() == 1
    return group


@pytest.fixture
def staff(readers):
    user = User.objects.create_user(username="oa-staff", password="x", is_staff=True)
    user.groups.add(readers)
    return user


def refused(response, message: str):
    assert response.status_code == 200
    assert message in response.content.decode()
    assert not APIToken.objects.exists() and not OAuthAuthorizationCode.objects.exists()


def test_a_limited_connection_holds_only_its_groups(staff, readers):
    raw = exchange(allow(signed_in(staff), reach="groups", groups=[readers.pk]))
    token = APIToken.objects.get()
    assert token.token_type == "oauth" and token.group_limited
    assert list(token.groups.all()) == [readers]
    assert {p.partition(".")[2] for p in acting(raw).get_all_permissions()} == {"view_webhookendpoint"}
    names = tool_names(raw)
    assert "list_webhooks" in names and not {"update_webhook", "logs_search", "blog_draft_post"} & names
    assert rpc(raw, "tools/call", name="logs_search", arguments={}).status_code == 403


def test_leaving_the_group_reaches_the_connection(staff, readers):
    raw = exchange(allow(signed_in(staff), reach="groups", groups=[readers.pk]))
    staff.groups.clear()
    assert tool_names(raw) == set()


@pytest.mark.parametrize("extra", [{}, {"reach": "all"}, {"reach": ""}])
def test_everything_stays_the_default(staff, extra):
    raw = exchange(allow(signed_in(staff), **extra))
    token = APIToken.objects.get()
    assert not token.group_limited and token.access_level == "staff"
    assert {"logs_search", "update_webhook"} <= tool_names(raw)


def test_a_limit_needs_a_group(staff):
    response = allow(signed_in(staff), reach="groups")
    refused(response, "Choose at least one group")
    # Asked again with everything the client sent, and the choice kept.
    form = response.content.decode()
    for value in ("mcp_x", "https://claude.ai/cb", params()["code_challenge"], "s1", "read write"):
        assert f'value="{value}"' in form
    assert response.context["form"].limiting
    assert "https://claude.ai" in response["Content-Security-Policy"]


def test_groups_without_the_limit_are_refused_not_widened(staff, readers):
    refused(allow(signed_in(staff), groups=[readers.pk]), "to use the groups")
    refused(allow(signed_in(staff), reach="all", groups=[readers.pk]), "to use the groups")
    refused(allow(signed_in(staff), reach="everything"), "Select a valid choice")


def test_only_your_own_groups(staff, readers):
    other = Group.objects.create(name="Not mine")
    client = signed_in(staff)
    page = client.get(URL, params()).content.decode()
    assert "Hook readers" in page and "Not mine" not in page
    refused(allow(client, reach="groups", groups=[readers.pk, other.pk]), "Select a valid choice")


def test_a_superuser_may_choose_any_group_and_loses_superuser(readers):
    root = User.objects.create_superuser(username="oa-root", password="x", email="r@x.test")
    raw = exchange(allow(signed_in(root), reach="groups", groups=[readers.pk]))
    assert acting(raw).is_superuser is False
    assert "logs_search" not in tool_names(raw)


def test_the_choice_is_offered_only_where_it_means_something(readers):
    loner = User.objects.create_user(username="oa-loner", password="x")
    assert 'name="reach"' not in signed_in(loner).get(URL, params()).content.decode()
    # A project's own User model that can't carry a limit.
    assert not consent_groups(SimpleNamespace(pk=1, is_superuser=True)).exists()


def test_the_page_says_what_a_group_allows_at_the_level_granted():
    group = Group.objects.create(name="Hook editors")
    group.permissions.set(Permission.objects.filter(codename__in=["change_webhookendpoint", "delete_webhookendpoint"]))
    user = User.objects.create_user(username="oa-user", password="x", is_staff=True)
    user.groups.add(group)

    def actions(scope):
        [choice] = signed_in(user).get(URL, params(scope)).context["group_choices"]
        return choice.allowed[0].actions

    assert actions("read write") == ("change", "delete")
    assert actions("read") == ("view",)


def test_deny_ignores_the_choice(staff):
    response = signed_in(staff).post(URL, params(decision="deny", reach="groups"))
    assert "error=access_denied" in response["Location"]
    assert not APIToken.objects.exists()


def test_a_limited_connection_can_be_revoked_by_its_client(staff, readers):
    raw = exchange(allow(signed_in(staff), reach="groups", groups=[readers.pk]))
    assert Client().post("/mcp/oauth/revoke", {"token": raw}).status_code == 200
    assert APIToken.objects.get().is_active is False
    assert APIToken.authenticate(raw, allow_group_limited=True)[0] is None


def test_unbound_form_has_no_problem(staff):
    form = ConsentForm(owner=staff, access_level="readonly")
    assert form.problem == "" and not form.limiting
