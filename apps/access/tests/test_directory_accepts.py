"""``accepts=``: other values the directory may send for one declared group.

``SMALLSTACK_DIRECTORY_ROLE_MAP`` rewrites a value for every declaration,
SmallStack's own tests included, so a project aliasing a renamed app role
("Service.Admin" → its own group) rerouted the framework's. An alias on the
declaration belongs to that declaration: it goes where the declaration goes.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.access import directory, registry, services
from apps.access.models import ManagedGroup
from apps.access.registry import map_directory_role, register_group, sync_groups

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def clean(monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})


@pytest.fixture
def planners(clean):
    register_group(
        "Planners",
        permissions=["auth.view_group"],
        app_label="tests",
        directory_role="Events.Planner",
        accepts=["Events.Organiser", " Events.Planner ", "Events.Organiser"],
    )
    register_group("Readers", permissions=["accounts.view_user"], app_label="tests", directory_role="Readers")
    sync_groups(source="test")
    return Group.objects.get(name="Planners")


def test_an_accepted_value_signs_in_as_the_declared_role(planners):
    assert registry.declared_groups()[0].accepts == ("Events.Organiser",)  # deduped, primary dropped
    identity = directory.sign_in_or_refuse("entra", "oid-1", ["Events.Organiser"])
    assert identity is not None and identity.user.groups.filter(pk=planners.pk).exists()
    assert identity.last_roles == ["Events.Planner"]  # stored as the declared role, never "unknown"
    assert directory.recognised_roles(["Events.Organiser", "Events.Planner"]) == ["Events.Planner"]


def test_the_alias_goes_where_the_declaration_goes(planners, monkeypatch):
    """A test that swaps the registry, as SmallStack's do, doesn't see a project's alias."""
    monkeypatch.setattr(registry, "_groups", {})
    assert directory.normalize_roles(["Events.Organiser"]) == ["Events.Organiser"]


def test_the_manifest_lists_only_the_declared_role(planners):
    values = {r["value"] for r in directory.manifest("entra")["appRoles"]}
    assert values == {"Events.Planner", "Readers"}


def test_no_value_may_mean_two_groups(clean):
    register_group("A", permissions=[], directory_role="A.Role", accepts=["Old.A"])
    with pytest.raises(ValueError, match=r"already accepted \(accepts=\) by group 'A'"):
        register_group("B", permissions=[], directory_role="Old.A")
    with pytest.raises(ValueError, match="already declared by group 'A'"):
        register_group("B", permissions=[], directory_role="B.Role", accepts=["A.Role"])
    with pytest.raises(ValueError, match="declare the directory_role too"):
        register_group("C", permissions=[], accepts=["Old.C"])
    with pytest.raises(ValueError, match="no spaces"):
        register_group("D", permissions=[], directory_role="D.Role", accepts=["Old D"])


def test_map_directory_role_takes_accepts(clean):
    register_group("Shipped", permissions=[], app_label="tests")
    map_directory_role("Shipped", "Shipped.Role", accepts=["Legacy.Shipped"])
    sync_groups(source="test")
    assert directory.normalize_roles(["Legacy.Shipped"]) == ["Shipped.Role"]
    with pytest.raises(ValueError, match="already accepted"):
        register_group("Other", permissions=[], directory_role="Legacy.Shipped")


def test_the_page_refuses_an_alias_for_another_group(planners):
    root = User.objects.create_superuser("root-accepts", password="p")
    local = Group.objects.create(name="Local planners")
    with pytest.raises(services.GroupRefused, match="accepted \\(accepts=\\) in code by group"):
        services.set_directory_role(local, "Events.Organiser", actor=root, source="test")


def test_the_group_payload_and_page_show_the_aliases(planners, client):
    managed = ManagedGroup.objects.get(group=planners)
    assert managed.as_dict()["directory_accepts"] == ["Events.Organiser"]
    assert ManagedGroup.objects.get(group__name="Readers").accepts == []
    client.force_login(User.objects.create_superuser("root-page", password="p"))
    page = client.get(reverse("access:group_detail", args=[planners.pk])).content.decode()
    assert "also accepted: <code>Events.Organiser</code>" in page
