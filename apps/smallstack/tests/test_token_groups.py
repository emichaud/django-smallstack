"""Group-limited API tokens (apps/smallstack/token_groups.py): the limit on the
user, on REST and MCP, and that nothing opens to a token that holds nothing."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import JsonResponse
from django.test import Client, RequestFactory
from django.urls import URLPattern, URLResolver, get_resolver

from apps.mcp.auth import check_tool_access
from apps.mcp.server import TOOL_REGISTRY, ToolDef
from apps.smallstack import token_groups
from apps.smallstack.api import api_view, authenticate_api_request
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()

JOB = "scheduler.view_scheduledjob"


def make_group(name: str, *perms: str) -> Group:
    group = Group.objects.create(name=name)
    for perm in perms:
        app_label, codename = perm.split(".")
        group.permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return group


def limited(user, *groups, level="staff"):
    return APIToken.create_token(user=user, name="t", access_level=level, groups=groups)


def bearer(raw: str) -> dict[str, str]:
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


def acting(raw: str):
    user, token = APIToken.authenticate(raw, allow_group_limited=True)
    assert user is not None
    return user


def rpc(raw: str, method: str, **params):
    return Client().post(
        "/mcp",
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}),
        content_type="application/json",
        **bearer(raw),
    )


def tool_names(raw: str) -> set[str]:
    return {t["name"] for t in rpc(raw, "tools/list").json()["result"]["tools"]}


@pytest.fixture
def root():
    return User.objects.create_superuser(username="tg-root", password="x", email="tg-root@x.test")


@pytest.fixture
def staff():
    return User.objects.create_user(username="tg-staff", password="x", is_staff=True)


# --- the user -------------------------------------------------------------------


def test_superuser_is_held_to_the_groups(root):
    _, raw = limited(root, make_group("Jobs", JOB))
    user = acting(raw)
    assert user.has_perm(JOB) and user.has_module_perms("scheduler")
    assert not user.has_perm("auth.delete_group") and not user.has_module_perms("auth")
    assert user.is_superuser is False
    assert user.get_all_permissions() == {JOB} == user.get_group_permissions()
    assert async_to_sync(user.ahas_perm)(JOB) and not async_to_sync(user.ahas_perm)("auth.delete_group")
    assert async_to_sync(user.ahas_module_perms)("scheduler")


@pytest.mark.parametrize("save", [lambda u: u.save(), lambda u: u.save(update_fields=["is_superuser", "first_name"])])
def test_saving_a_limited_superuser_does_not_demote_them(root, save):
    _, raw = limited(root, make_group("Jobs", JOB))
    user = acting(raw)
    user.first_name = "Still root"
    save(user)
    assert user.is_superuser is False  # the instance stays limited
    user.refresh_from_db()
    assert user.is_superuser is False and not user.has_perm("auth.delete_group")
    row = User.objects.get(pk=root.pk)
    assert row.is_superuser and row.first_name == "Still root"


def test_limit_follows_membership_and_the_group(staff):
    group = make_group("Jobs", JOB, "scheduler.change_scheduledjob")
    staff.groups.add(group, make_group("Other", "auth.view_group"))
    _, raw = limited(staff, group)
    assert acting(raw).get_all_permissions() == {JOB, "scheduler.change_scheduledjob"}
    group.permissions.remove(Permission.objects.get(codename="change_scheduledjob"))
    assert acting(raw).get_all_permissions() == {JOB}
    staff.groups.remove(group)
    assert acting(raw).get_all_permissions() == set()


def test_deleting_the_last_group_leaves_nothing(root):
    group = make_group("Jobs", JOB)
    token, raw = limited(root, group)
    group.delete()
    token.refresh_from_db()
    assert token.group_limited
    assert acting(raw).get_all_permissions() == set()


def test_direct_permission_outside_the_groups_is_not_held(staff):
    staff.user_permissions.add(Permission.objects.get(codename="view_group"))
    group = make_group("Jobs", JOB)
    staff.groups.add(group)
    _, raw = limited(staff, group)
    assert acting(raw).get_user_permissions() == set()
    assert not acting(raw).has_perm("auth.view_group")


def test_group_only_permissions_need_membership(root):
    from apps.access.permissions import group_has_perm

    group = make_group("Jobs", JOB)
    _, raw = limited(root, group)
    assert not group_has_perm(acting(raw), JOB)
    root.groups.add(group, make_group("Other", "auth.view_group"))
    assert group_has_perm(acting(raw), JOB)
    assert not group_has_perm(acting(raw), "auth.view_group")


def test_ordinary_token_is_unchanged(root):
    _, raw = APIToken.create_token(user=root, name="plain")
    user, _ = APIToken.authenticate(raw)
    assert user.is_superuser and user.has_perm("auth.delete_group") and not token_groups.is_limited(user)


# --- refused by default ------------------------------------------------------------


def test_authenticate_refuses_unless_the_caller_opts_in(root):
    token, raw = limited(root, make_group("Jobs", JOB))
    assert APIToken.authenticate(raw) == (None, token)
    token.refresh_from_db()
    assert token.last_used_at is None


def test_user_model_without_the_mixin_is_refused():
    token = SimpleNamespace(group_limited=True, user=SimpleNamespace(is_superuser=True))
    assert token_groups.apply(token) is False


def test_json_view_refuses_unless_it_checks_permissions(root):
    _, raw = limited(root, make_group("Jobs", JOB))
    request = RequestFactory().get("/x/", **bearer(raw))
    user, err = authenticate_api_request(request)
    assert user is None and err.status_code == 403 and json.loads(err.content)["code"] == "token_limited"
    user, err = authenticate_api_request(RequestFactory().get("/x/", **bearer(raw)), checks_permissions=True)
    assert err is None and user.has_perm(JOB)


def test_api_view_permission(root, staff):
    @api_view(require_staff=True)
    def undeclared(request):
        return {"ok": True}

    @api_view(permission=JOB)
    def declared(request):
        return {"ok": True}

    def status(view, raw):
        response = view(RequestFactory().get("/x/", **bearer(raw)))
        assert isinstance(response, JsonResponse)
        return response.status_code

    _, holds = limited(root, make_group("Jobs", JOB))
    _, lacks = limited(root, make_group("Groups", "auth.view_group"))
    _, plain = APIToken.create_token(user=staff, name="plain")
    assert [status(undeclared, r) for r in (holds, lacks, plain)] == [403, 403, 200]
    # A declared permission is asked of everyone, not only limited tokens.
    assert [status(declared, r) for r in (holds, lacks, plain)] == [200, 403, 403]


def test_api_view_permission_without_auth_is_a_mistake():
    with pytest.raises(ValueError, match="require_auth"):
        api_view(require_auth=False, permission=JOB)


def _routes(patterns, prefix=""):
    for p in patterns:
        route = prefix + str(p.pattern)
        if isinstance(p, URLResolver):
            yield from _routes(p.url_patterns, route)
        elif isinstance(p, URLPattern):
            yield route


def _example_path(route: str) -> str | None:
    samples = {"int": "1", "uuid": "00000000-0000-0000-0000-000000000001"}
    path = re.sub(r"<(?:(\w+):)?\w+>", lambda m: samples.get(m[1], "x"), route)
    path = re.sub(r"\(\?P<\w+>[^)]*\)", "1", path)
    path = path.replace("^", "").replace("$", "").replace(r"\Z", "").replace(r"\.", ".").replace("\\", "")
    return None if re.search(r"[()\[\]*+?|]", path) else "/" + path


@pytest.mark.parametrize("method", ["get", "post"])
def test_no_url_opens_to_a_token_that_holds_nothing(root, method):
    """Every route in the project: a superuser's token limited to a group with
    no permissions gets a 2xx only where an anonymous caller does."""
    _, raw = limited(root, make_group("Empty"))
    client = Client(raise_request_exception=False)
    paths = sorted({p for p in map(_example_path, _routes(get_resolver().url_patterns)) if p})
    # JSON-RPC answers 200 with the refusal inside; its tools have their own sweep below.
    paths = [p for p in paths if p.rstrip("/") != "/mcp"]
    assert len(paths) > 200, "the walk found too few routes to mean anything"

    def ask(path, **extra):
        kwargs = {"data": "{}", "content_type": "application/json"} if method == "post" else {}
        return getattr(client, method)(path, **kwargs, **extra).status_code

    opened = [p for p in paths if 200 <= ask(p, **bearer(raw)) < 300 and not 200 <= ask(p) < 300]
    assert opened == []


def test_no_mcp_tool_opens_to_a_token_that_holds_nothing(root):
    token, raw = limited(root, make_group("Empty"))
    assert len(TOOL_REGISTRY) > 50
    assert tool_names(raw) == set()
    acting(raw)
    assert [n for n, t in TOOL_REGISTRY.items() if check_tool_access(token, t) is None] == []


def test_mcp_resources_are_not_offered(root):
    _, raw = limited(root, make_group("Jobs", JOB))
    _, plain = APIToken.create_token(user=root, name="plain")
    listed = rpc(plain, "resources/list").json()["result"]["resources"]
    assert rpc(raw, "resources/list").json()["result"]["resources"] == []
    for resource in listed[:1]:
        assert "error" in rpc(raw, "resources/read", uri=resource["uri"]).json()


#: Offered to any limited token whose groups grant something (test_token_gates.py).
HELP = {"search_all", "search_help", "search_help_docs"}
DATASETS = {"list_datasets", "describe_dataset"}


# --- opened by the right group ------------------------------------------------------


def _webhook_groups():
    return (
        make_group("Hook reader", "webhooks.view_webhookendpoint"),
        make_group("Hook editor", "webhooks.change_webhookendpoint"),
    )


def test_crudview_rest_asks_the_model_permission(root):
    from apps.webhooks.views import WebhookEndpointCRUDView

    assert not WebhookEndpointCRUDView.uses_model_permissions()  # it asks nobody else
    reader, editor = _webhook_groups()
    url = next(p for p in map(_example_path, _routes(get_resolver().url_patterns))
               if p and p.startswith("/") and "/api/" in p and p.endswith("webhooks/endpoints/"))
    _, read = limited(root, reader)
    _, other = limited(root, make_group("Jobs", JOB))
    client = Client()
    assert client.get(url, **bearer(read)).status_code == 200
    assert client.get(url, **bearer(other)).status_code == 403
    body = {"data": "{}", "content_type": "application/json"}
    assert client.post(url, **body, **bearer(read)).status_code == 403
    _, edit = limited(root, editor)
    assert client.get(url, **bearer(edit)).status_code == 200  # change grants view
    assert client.post(url, **body, **bearer(edit)).status_code == 403  # but not add


def test_mcp_lists_and_runs_only_what_the_groups_grant(root):
    reader, editor = _webhook_groups()
    _, read = limited(root, reader)
    reads = {"list_webhooks", "get_webhook", "search_webhook_endpoints"} | HELP | DATASETS
    assert tool_names(read) == reads
    assert rpc(read, "tools/call", name="list_webhooks", arguments={}).json()["result"]["isError"] is False
    assert rpc(read, "tools/call", name="delete_webhook", arguments={"id": 1}).status_code == 403
    _, edit = limited(root, editor)
    assert tool_names(edit) == reads | {"update_webhook"}
    # The access level still applies on top: staff tools refuse every read-only token.
    _, edit_readonly = limited(root, editor, level="readonly")
    assert tool_names(edit_readonly) == reads - {"list_webhooks", "get_webhook"}


def test_groups_never_let_a_non_staff_owner_into_staff_tools():
    user = User.objects.create_user(username="tg-plain", password="x")
    group = make_group("Hook reader", "webhooks.view_webhookendpoint")
    user.groups.add(group)
    _, raw = limited(user, group, level="readonly")
    assert tool_names(raw) == HELP | DATASETS
    assert rpc(raw, "tools/call", name="list_datasets", arguments={}).json()["result"]["structuredContent"] == {
        "results": []
    }


def test_tool_permission_is_asked_of_every_token(root, staff):
    tool = ToolDef(name="t", description="", permission=JOB)
    holds, _ = limited(root, make_group("Jobs", JOB))
    lacks, _ = limited(root, make_group("Groups", "auth.view_group"))
    plain, _ = APIToken.create_token(user=staff, name="plain")
    # Read back, as authenticate does: each token brings its own user instance.
    tokens = [APIToken.objects.get(pk=t.pk) for t in (holds, lacks, plain)]
    assert [check_tool_access(t, tool) for t in tokens] == [None, "permission_required", "permission_required"]


def test_datasets_ask_a_limited_token_for_the_model(root):
    from apps.datasets.registry import all_defs, user_may_view_model

    _, raw = limited(root, make_group("Empty"))
    user = acting(raw)
    assert [d.key for d in all_defs() if user_may_view_model(d, user)] == []


# --- minting --------------------------------------------------------------------------


def test_create_token_rules(root, staff):
    inside, outside = make_group("In", JOB), make_group("Out", JOB)
    staff.groups.add(inside)
    for owner, groups, level, why in [
        (staff, [outside], "staff", "isn't in Out"),
        (staff, [], "staff", "at least one group"),
        (root, [inside], "auth", "auth-level"),
    ]:
        with pytest.raises(ValueError, match=why):
            APIToken.create_token(user=owner, access_level=level, groups=groups)
    assert not APIToken.objects.exists()
    assert limited(staff, inside)[0].group_limited
    assert limited(root, outside)[0].group_limited


def test_cli_group_option(staff, capsys):
    group = make_group("Jobs", JOB)
    staff.groups.add(group)
    call_command("create_api_token", "tg-staff", "--group", "Jobs")
    token = APIToken.objects.get()
    assert token.group_limited and list(token.groups.all()) == [group]
    assert "Limited to groups: Jobs" in capsys.readouterr().out
    make_group("Out")
    for name, why in [("Nope", "No such group: Nope"), ("Out", "isn't in Out")]:
        with pytest.raises(CommandError, match=why):
            call_command("create_api_token", "tg-staff", "--group", name)
    assert APIToken.objects.count() == 1


def test_mcp_refusal_of_a_limited_token_is_what_the_docs_say(root):
    """CHANGELOG accuracy (evaluation 56, G2): a CRUD MCP tool the token's groups
    don't allow is hidden and refused before it runs, with -32600
    ``Forbidden: permission_required``: not ``not_permitted`` naming the token."""
    from pathlib import Path

    reader, _ = _webhook_groups()
    _, read = limited(root, reader)
    assert "delete_webhook" not in tool_names(read)
    reply = rpc(read, "tools/call", name="delete_webhook", arguments={"id": 1}).json()
    assert reply["error"]["code"] == -32600
    assert reply["error"]["message"] == "Forbidden: permission_required"
    repo = Path(__file__).resolve().parents[3]
    docs = ("apps/smallstack/docs/api-tokens.md", "docs/skills/access-control.md", "docs/skills/manage-api-tokens.md")
    for doc in docs:
        text = " ".join((repo / doc).read_text(encoding="utf-8").split())
        assert "Forbidden: permission_required" in text, doc
        assert "MCP tool calls answer `not_permitted`" not in text, doc
        assert "MCP `not_permitted`)" not in text, doc
        assert "an MCP tool answers `not_permitted`" not in text, doc
