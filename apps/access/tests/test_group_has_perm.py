"""``group_has_perm``: a permission for named people, which a superuser doesn't
pass just by being one.

``has_perm`` is always true for a superuser, and so is Django's own
``get_group_permissions`` (it returns every permission for one), so a page
meant for named people couldn't leave the administrators out.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.template import Context, Template

from apps.access.permissions import group_has_perm

pytestmark = pytest.mark.django_db

User = get_user_model()
PERM = "accounts.view_user"


def _perm() -> Permission:
    return Permission.objects.get(content_type__app_label="accounts", codename="view_user")


@pytest.fixture
def named():
    group = Group.objects.create(name="Org chart viewers")
    group.permissions.add(_perm())
    return group


def test_a_member_of_a_granting_group_holds_it(named):
    user = User.objects.create_user("named-person")
    user.groups.add(named)
    assert group_has_perm(user, PERM)
    assert not group_has_perm(user, "accounts.delete_user")


def test_a_superuser_holds_it_only_through_a_group(named):
    admin = User.objects.create_superuser("named-admin", password="p")
    assert admin.has_perm(PERM) and PERM in admin.get_group_permissions()  # the trap
    assert not group_has_perm(admin, PERM)
    admin = User.objects.get(pk=admin.pk)
    admin.groups.add(named)
    assert group_has_perm(admin, PERM)


def test_a_direct_permission_an_inactive_or_anonymous_account_dont_count(named):
    direct = User.objects.create_user("named-direct")
    direct.user_permissions.add(_perm())
    assert direct.has_perm(PERM) and not group_has_perm(direct, PERM)

    gone = User.objects.create_user("named-gone", is_active=False)
    gone.groups.add(named)
    assert not group_has_perm(gone, PERM)
    assert not group_has_perm(AnonymousUser(), PERM)
    assert not group_has_perm(None, PERM)


def test_a_malformed_permission_raises(named):
    with pytest.raises(ValueError, match="app_label.codename"):
        group_has_perm(User.objects.create_user("named-bad"), "view_user")


def test_it_reads_the_groups_once_per_user_object(named, django_assert_num_queries):
    user = User.objects.create_user("named-cached")
    user.groups.add(named)
    user = User.objects.get(pk=user.pk)
    with django_assert_num_queries(1):
        assert group_has_perm(user, PERM)
        assert not group_has_perm(user, "accounts.delete_user")


def test_the_template_filter(named):
    admin = User.objects.create_superuser("named-tpl-admin", password="p")
    member = User.objects.create_user("named-tpl-member")
    member.groups.add(named)
    tpl = Template(
        '{% load smallstack_access %}{% if u|group_has_perm:"accounts.view_user" %}yes{% else %}no{% endif %}'
        '{% if u|group_has_perm:"nonsense" %}!{% endif %}'
    )
    assert tpl.render(Context({"u": member})) == "yes"
    assert tpl.render(Context({"u": admin})) == "no"


def test_it_works_as_a_crudview_gate(client, named, monkeypatch):
    """The documented use: required_permission over group_has_perm, on every surface."""
    from django.urls import reverse

    from apps.webhooks.views import WebhookReceiverCRUDView

    monkeypatch.setattr(
        WebhookReceiverCRUDView,
        "required_permission",
        staticmethod(lambda request: group_has_perm(request.user, PERM)),
    )
    admin = User.objects.create_superuser("named-gate-admin", password="p")
    member = User.objects.create_user("named-gate-member", is_staff=True)
    member.groups.add(named)
    client.force_login(admin)
    assert client.get(reverse("webhooks/receivers-list")).status_code == 403
    client.force_login(member)
    assert client.get(reverse("webhooks/receivers-list")).status_code == 200
