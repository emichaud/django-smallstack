"""T3-10/c1077 (minors-notes C2-7): a group name written wholly in another
alphabet that reads as an existing Latin one (Cyrillic ``сор`` for ``cop``,
Greek ``ΤΑΧΙ`` for ``taxi``) is refused as that name, on every surface that
makes or renames a group: the Access page, REST, the CLI, Django admin's form.
Words mixing alphabets were refused already (b9b66cd); this is the confusables
skeleton (UTS #39) for single letters drawn like a Latin one."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command
from django.urls import reverse

from apps.access import services
from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db

CYR_COP = "сор"  # с о р, all Cyrillic
CYR_BETA = "ВЕТА"  # В Е Т А
GREEK_TAXI = "ΤΑΧΙ"  # Τ Α Χ Ι
ARM_SOS = "ՏՕՏ"  # Տ Օ Տ, Armenian capitals
CHEROKEE_HAM = "ᎻᎪᎷ"  # Ꮋ Ꭺ Ꮇ


@pytest.fixture
def root(db):
    return get_user_model().objects.create_superuser("c27-root", "c27@example.com", "pw-123456")


@pytest.mark.parametrize(
    ("latin", "lookalike"),
    [("cop", CYR_COP), ("beta", CYR_BETA), ("taxi", GREEK_TAXI), ("SOS", ARM_SOS), ("HAM", CHEROKEE_HAM)],
)
def test_a_whole_script_lookalike_reads_as_the_latin_name(root, latin, lookalike):
    assert services.group_name_key(lookalike) == services.group_name_key(latin)
    services.create_group(latin, actor=root, source="cli")
    with pytest.raises(services.GroupRefused, match="looks like") as refused:
        services.create_group(lookalike, actor=root, source="cli")
    assert refused.value.status == 400
    assert not Group.objects.filter(name=lookalike).exists()


def test_either_order_and_a_rename_are_refused(root):
    services.create_group(CYR_COP, actor=root, source="cli")
    with pytest.raises(services.GroupRefused, match="looks like"):
        services.create_group("COP", actor=root, source="cli")
    other = services.create_group("c27 other", actor=root, source="cli")
    with pytest.raises(services.GroupRefused, match="looks like"):
        services.rename_group(other, "cop", actor=root, source="cli")


def test_names_that_dont_look_alike_still_coexist(root):
    for name in ["Ops", "Москва", "Ops Москва", "мир", "μService", "Ωmega", "δέλτα", "c27-cop", "cep"]:
        services.create_group(name, actor=root, source="cli")
    services.create_group("cop", actor=root, source="cli")
    assert Group.objects.filter(name="cop").exists() and Group.objects.filter(name="мир").exists()


def test_the_access_page_refuses_it(client, root):
    Group.objects.create(name="cop")
    client.force_login(root)
    resp = client.post(reverse("access:group_create"), {"name": CYR_COP}, follow=True)
    assert "looks like" in resp.content.decode()
    assert not Group.objects.filter(name=CYR_COP).exists()


def test_rest_create_and_rename_refuse_it(root):
    Group.objects.create(name="taxi")
    Group.objects.create(name="c27-rest")
    agent = Agent(root, access_level="auth")
    resp = agent.rest("POST", "/smallstack/api/access/groups/", {"name": GREEK_TAXI})
    assert resp.status_code == 400 and "looks like" in json.dumps(resp.json(), ensure_ascii=False)
    resp = agent.rest("PATCH", "/smallstack/api/access/groups/c27-rest/", {"name": GREEK_TAXI})
    assert resp.status_code == 400 and "looks like" in json.dumps(resp.json(), ensure_ascii=False)
    assert not Group.objects.filter(name=GREEK_TAXI).exists() and Group.objects.filter(name="c27-rest").exists()


def test_the_cli_refuses_it(root):
    Group.objects.create(name="beta")
    with pytest.raises(CommandError, match="looks like"):
        call_command("access", "group", "new", CYR_BETA, stdout=StringIO())
    assert not Group.objects.filter(name=CYR_BETA).exists()


def test_the_admin_group_form_refuses_it(client, root):
    Group.objects.create(name="cop")
    client.force_login(root)
    client.post("/admin/auth/group/add/", {"name": CYR_COP})
    assert not Group.objects.filter(name=CYR_COP).exists()
