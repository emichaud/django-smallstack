"""The mint form's groups: who may pick what, the preview, and the token's page."""

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse

from apps.smallstack.models import APIToken
from apps.tokenmgr.forms import TokenCreateForm

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture
def editors():
    group = Group.objects.create(name="Hook editors")
    group.permissions.add(
        *Permission.objects.filter(content_type__app_label="webhooks", codename__endswith="_webhookendpoint")
    )
    return group


@pytest.fixture
def other():
    return Group.objects.create(name="Somebody else's")


@pytest.fixture
def staff(editors):
    user = User.objects.create_user(username="boss", password="x", is_staff=True)
    user.groups.add(editors)
    return user


@pytest.fixture
def root():
    return User.objects.create_superuser(username="root", password="x", email="r@x.test")


def data(user, **extra):
    return {"user": user.pk, "name": "ci", "access_level": "staff", "description": "", **extra}


def signed_in(user):
    client = Client()
    client.force_login(user)
    return client


def test_only_your_own_groups_are_offered(staff, root, editors, other):
    assert list(TokenCreateForm(request_user=staff).fields["groups"].queryset) == [editors]
    assert set(TokenCreateForm(request_user=root).fields["groups"].queryset) >= {editors, other}


@pytest.mark.parametrize("reach", [None, "all"])
def test_not_limited_by_default(staff, reach):
    form = TokenCreateForm(data(staff, **({"reach": reach} if reach else {})), request_user=staff)
    assert form.is_valid(), form.errors
    assert form.chosen_groups() is None


@pytest.mark.parametrize("reach", [None, "all"])
def test_groups_without_the_limit_are_refused_not_ignored(staff, editors, reach):
    form = TokenCreateForm(data(staff, groups=[editors.pk], **({"reach": reach} if reach else {})), request_user=staff)
    assert not form.is_valid() and "reach" in form.errors


def test_bad_choices_are_refused(staff, root, editors, other):
    def errors(minter, **extra):
        form = TokenCreateForm(data(extra.pop("owner", minter), reach="groups", **extra), request_user=minter)
        form.is_valid()
        return form.errors.get("groups")

    assert errors(staff)  # none chosen
    assert errors(staff, groups=[other.pk])  # not theirs
    assert errors(root, owner=staff, groups=[other.pk])  # the owner isn't in it
    assert errors(root, groups=[editors.pk], access_level="auth")
    assert not errors(root, groups=[other.pk])


def test_mint_then_open_the_token(staff, editors):
    client = signed_in(staff)
    response = client.post(reverse("tokenmgr:token-create"), data(staff, reach="groups", groups=[editors.pk]))
    assert response.status_code == 302
    token = APIToken.objects.get()
    assert token.group_limited and list(token.groups.all()) == [editors]
    page = client.get(reverse("tokenmgr:tokens-detail", kwargs={"pk": token.pk}))
    assert page.context["token_groups"] == [editors]
    assert [line.actions for line in page.context["allowed"]] == [("view", "add", "change", "delete")]
    editors.delete()
    page = client.get(reverse("tokenmgr:tokens-detail", kwargs={"pk": token.pk}))
    assert page.context["token_groups"] == [] and page.context["allowed"] == []


def test_preview_says_what_the_token_could_do(staff, editors):
    client, url = signed_in(staff), reverse("tokenmgr:token-reach")

    def actions(**extra):
        response = client.post(url, data(staff, reach="groups", groups=[editors.pk], **extra))
        assert response.status_code == 200
        return [line.actions for line in response.context["allowed"]]

    assert actions() == [("view", "add", "change", "delete")]
    assert actions(access_level="readonly") == [("view",)]
    # Before a name is typed, too: the preview doesn't need the whole form.
    assert actions(name="") == [("view", "add", "change", "delete")]
    assert not APIToken.objects.exists()


def test_preview_does_not_describe_a_group_you_may_not_pick(staff, other):
    response = signed_in(staff).post(
        reverse("tokenmgr:token-reach"), data(staff, reach="groups", groups=[other.pk])
    )
    assert "allowed" not in response.context and other.name not in response.content.decode()


def test_preview_needs_a_sign_in():
    assert Client().post(reverse("tokenmgr:token-reach")).status_code == 302


def test_explorer_form_and_admin_never_change_the_groups(staff, root, editors):
    from django.contrib import admin
    from django.test import RequestFactory

    token, _ = APIToken.create_token(user=staff, name="t", groups=[editors])
    request = RequestFactory().get("/")
    request.user = root
    readonly = admin.site._registry[APIToken].get_readonly_fields(request, token)
    assert {"group_limited", "groups"} <= set(readonly)
