"""What the bundled MCP tools and REST endpoints ask of a group-limited token,
and that passing one gate doesn't show another model's data."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.test import Client, RequestFactory
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from apps.access.registry import declared_groups
from apps.mcp.server import TOOL_REGISTRY
from apps.smallstack import token_groups
from apps.smallstack.api import api_view
from apps.smallstack.models import APIToken
from apps.smallstack.token_groups import needs

from .test_token_groups import acting, bearer, limited, make_group, root, rpc, staff, tool_names  # noqa: F401

pytestmark = pytest.mark.django_db

#: Open to a token whose groups grant anything: the bundled help, and a search
#: that finds only what the token may view.
HELP_TOOLS = {"search_all", "search_help", "search_help_docs"}
D = "smallstack_dashboards."


def group_named(name: str):
    spec = next(s for s in declared_groups() if s.name == name)
    return make_group(f"t {name}", *spec.permissions)


def call(raw: str, tool: str, **arguments):
    response = rpc(raw, "tools/call", name=tool, arguments=arguments).json()
    assert "result" in response, response
    return response["result"]


def _callbacks(patterns):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from _callbacks(p.url_patterns)
        elif isinstance(p, URLPattern):
            yield p.callback


def _rest_gates():
    """Every gate a bundled REST view declares."""
    for callback in _callbacks(get_resolver().url_patterns):
        declared = getattr(callback, "token_declaration", None) or getattr(
            getattr(callback, "view_class", None), "limited_gate", None
        )
        if declared is not None:
            yield from declared.values() if isinstance(declared, dict) else [declared]


# --- the declarations -----------------------------------------------------------


def test_every_bundled_tool_declares_what_it_needs():
    undeclared = [n for n, t in TOOL_REGISTRY.items() if t.permission is None and t.limited_gate is None]
    assert undeclared == []


def test_every_permission_named_exists():
    """A misspelt one would refuse every token, silently."""
    gates = [g for g in _rest_gates() if isinstance(g, needs)]
    assert len(gates) > 40, "the walk found too few views to mean anything"
    gates += [t.limited_gate for t in TOOL_REGISTRY.values() if isinstance(t.limited_gate, needs)]
    known = {f"{a}.{c}" for a, c in Permission.objects.values_list("content_type__app_label", "codename")}
    assert {p for g in gates for p in g.permissions} - known == set()
    ours = [s for s in declared_groups() if s.app_label.startswith("smallstack")]
    assert {p for s in ours for p in s.permissions} - known == set()


def test_needs():
    held = {"a.change_x", "a.add_x"}
    user = SimpleNamespace(has_perm=held.__contains__)
    assert needs("a.view_x", "a.add_x")(user)  # change grants view
    assert needs("a.view_x", "a.delete_x").missing(user) == ["a.delete_x"]
    for bad in [(), ("view_x",)]:
        with pytest.raises(ValueError):
            needs(*bad)


def test_api_view_limited_gate(root, staff):  # noqa: F811
    gates = {"GET": needs("auth.view_group"), "POST": lambda user: 1 / 0}

    @api_view(methods=["GET", "POST", "DELETE"], limited_gate=gates)
    def view(request):
        return {"ok": True}

    _, holds = limited(root, make_group("Groups", "auth.view_group"))
    _, lacks = limited(root, make_group("Perms", "auth.view_permission"))
    _, plain = APIToken.create_token(user=staff, name="plain")

    def ask(raw, method="get"):
        response = view(getattr(RequestFactory(), method)("/x/", **bearer(raw)))
        return response.status_code, json.loads(response.content).get("code")

    assert ask(holds) == (200, None)
    assert ask(lacks) == (403, "permission_denied")
    assert ask(holds, "post") == (403, "permission_denied")  # a gate that raises refuses
    assert ask(holds, "delete") == (403, "token_limited")  # a method nobody declared
    # Unlike permission=, it is asked of limited tokens only.
    assert [ask(plain, m)[0] for m in ("get", "post", "delete")] == [200, 200, 200]
    with pytest.raises(ValueError, match="require_auth"):
        api_view(require_auth=False, limited_gate=needs("auth.view_group"))


def test_an_unrelated_permission_opens_only_the_help(root):  # noqa: F811
    _, raw = limited(root, make_group("Perms", "auth.view_permission"))
    assert tool_names(raw) == HELP_TOOLS


def test_ordinary_tokens_keep_their_tools(staff):  # noqa: F811
    """Staff holding no permission at all still have what they had."""
    _, raw = APIToken.create_token(user=staff, name="plain", access_level="staff")
    assert {
        "blog_draft_post", "runbook_put_document", "dashboard_add_card", "metric_value", "logs_search",
        "request_approval", "test_webhook", "calendar_events", "list_datasets",
    } <= tool_names(raw)  # fmt: skip
    client = Client()
    for name in ("runbook:api_documents", "notifications:api_list", "search:api"):
        assert client.get(reverse(name), **bearer(raw)).status_code == 200


# --- the shipped groups ------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "has", "lacks"),
    [
        ("Blog writer", {"blog_draft_post", "list_blogs"}, {"blog_publish_post", "blog_publish_runbook_document"}),
        ("Blog publisher", {"blog_draft_post", "blog_publish_post", "blog_unpublish_post"}, {"delete_blog_post"}),
        ("Runbook reader", {"runbook_get_document"}, {"runbook_put_document", "runbook_delete_document"}),
        ("Runbook editor", {"runbook_put_document", "runbook_move_document"}, {"runbook_delete_document"}),
        ("Dashboard viewer", {"dashboard_snapshot", "metric_value", "report_values"}, {"dashboard_add_card"}),
        ("Dashboard builder", {"dashboard_add_card", "goal_list_capture"}, {"delete_dashboard"}),
        ("Metric recorder", {"metric_record_value"}, {"update_metric", "metric_delete_value", "dashboard_snapshot"}),
        ("Webhook operator", {"replay_delivery", "summary_deliveries"}, {"update_webhook", "delete_webhook"}),
        ("Event editor", {"event_skip_date", "calendar_events"}, {"delete_event"}),
        ("Approval requester", {"request_approval", "get_approval"}, {"decide_approval"}),
        ("Approver", {"decide_approval", "review_approvals"}, {"request_approval"}),
        ("Log reader", {"logs_search", "logs_capture_start"}, {"metric_value"}),
        ("Access reviewer", {"access_explain_user", "access_findings"}, {"access_request_membership"}),
    ],
)
def test_a_shipped_group_opens_its_job_and_no_more(root, name, has, lacks):  # noqa: F811
    _, raw = limited(root, group_named(name))
    names = tool_names(raw)
    assert has <= names
    assert not lacks & names


def test_blog_writer_drafts_but_cannot_publish(root):  # noqa: F811
    from apps.blog.models import Blog, Post

    blog = Blog.objects.create(name="News", slug="news", owner=root)
    _, raw = limited(root, group_named("Blog writer"))
    drafted = call(raw, "blog_draft_post", blog=blog.slug, title="Hello", body_markdown="Hi")
    assert drafted["isError"] is False
    post = Post.objects.get()
    assert post.status == Post.Status.DRAFT
    assert rpc(raw, "tools/call", name="blog_publish_post", arguments={"post": post.pk}).status_code == 403
    post.refresh_from_db()
    assert post.status == Post.Status.DRAFT


# --- one gate doesn't open another model's data ----------------------------------------


def test_a_request_can_point_only_at_what_the_token_may_view(root):  # noqa: F811
    from apps.approvals.resolvers import resolve_target

    _, raw = limited(root, group_named("Approval requester"))
    target = f"accounts.user:{root.pk}"
    obj, problem = resolve_target(target, acting(raw))
    assert obj is None and "accounts.view_user" in problem
    # The same answer for a row that isn't there: no telling which ids exist.
    assert resolve_target("accounts.user:999999", acting(raw)) == (None, problem)
    assert resolve_target(target, root) == (root, None)


def test_a_dashboard_shows_only_data_the_token_may_read(root):  # noqa: F811
    from apps.dashboards.components import _TYPES, ComponentType, available_widgets, register_component_type
    from apps.dashboards.models import Dashboard, Metric

    Metric.objects.create(key="people", name="People", dataset="smallstack_users", agg="count")
    register_component_type(ComponentType(key="tg-custom", label="C", template="x", build=lambda c, x: {}))
    try:
        widget = available_widgets()[0][0]
        board = Dashboard.objects.create(
            name="Ops",
            slug="ops",
            layout=[
                {"id": "c1", "type": "metric", "metric": "people", "x": 0, "y": 0, "w": 3, "h": 2},
                {"id": "c2", "type": "text", "options": {"markdown": "note"}, "x": 3, "y": 0, "w": 3, "h": 2},
                {"id": "c3", "type": "tg-custom", "x": 6, "y": 0, "w": 3, "h": 2},
                {"id": "c4", "type": "widget", "options": {"widget": widget}, "x": 9, "y": 0, "w": 3, "h": 2},
            ],
        )
        viewer = group_named("Dashboard viewer")
        _, raw = limited(root, viewer)
        _, reads = limited(root, viewer, make_group("People", "accounts.view_user"))

        def cells(token):
            result = call(token, "dashboard_snapshot", dashboard=board.slug)["structuredContent"]
            return {c["id"]: c for c in result["cells"]}

        seen = cells(raw)
        assert seen["c1"]["restricted"] and "result" not in seen["c1"]
        assert not seen["c2"].get("restricted")
        # A card type that doesn't say it asks the viewer's permissions.
        assert seen["c3"]["restricted"] and seen["c4"]["restricted"]
        assert cells(reads)["c1"]["result"]["value"] >= 1
        assert "not_permitted" in json.dumps(call(raw, "metric_rows", key="people"))
    finally:
        _TYPES.pop("tg-custom", None)


def test_owned_rows_ask_the_model_permission(root):  # noqa: F811
    from apps.dashboards.models import Dashboard, Metric, metric_usage

    metric = Metric.objects.create(key="people", name="People", dataset="smallstack_users", agg="count")
    layout = [{"id": "c1", "type": "metric", "metric": "people"}]
    board = Dashboard.objects.create(name="Ops", slug="ops", layout=layout)
    _, raw = limited(root, make_group("Metrics", D + "view_metric"))
    user = acting(raw)
    assert metric.can_view(user) and not board.can_view(user)
    assert metric_usage(metric, user)["boards"] == []
    assert len(metric_usage(metric, root)["boards"]) == 1


def test_a_provider_calendar_names_no_model_so_it_is_not_offered(root):  # noqa: F811
    from apps.calendar.core import can_view

    provider_only = SimpleNamespace(dataset=None, spec=SimpleNamespace(access="authenticated"))
    _, raw = limited(root, group_named("Event editor"))
    assert not can_view(acting(raw), provider_only)
    assert can_view(root, provider_only)


def test_search_finds_only_what_the_token_may_view(root):  # noqa: F811
    _, raw = limited(root, make_group("Perms", "auth.view_permission"))
    response = Client().get(reverse("search:api"), **bearer(raw)).json()
    assert {s["kind"] for s in response["sources"]} <= {"help"}
    hits = Client().get(reverse("search:api"), {"q": root.username}, **bearer(raw)).json()["results"]
    assert {h["model_label"] for h in hits} <= {"help.HelpArticle"}


def test_datasets_open_one_at_a_time(root):  # noqa: F811
    _, raw = limited(root, make_group("People", "accounts.view_user"))
    listed = call(raw, "list_datasets")["structuredContent"]["results"]
    assert {d["key"] for d in listed} == {"smallstack_users"}
    assert call(raw, "describe_dataset", key="smallstack_users")["isError"] is False
    assert call(raw, "describe_dataset", key="smallstack_log_records")["isError"] is True


def test_runbook_rest_asks_per_method(root):  # noqa: F811
    from apps.runbook import service

    service.create_runbook("ops", owner=root)
    url = reverse("runbook:api_document", args=["ops", "page"])
    body = {"data": json.dumps({"body": "# Hi"}), "content_type": "application/json"}
    _, editor = limited(root, group_named("Runbook editor"))
    _, reader = limited(root, group_named("Runbook reader"))
    client = Client()
    assert client.put(url, **body, **bearer(reader)).status_code == 403
    assert client.put(url, **body, **bearer(editor)).status_code == 200
    assert client.get(url, **bearer(reader)).status_code == 200
    refused = client.delete(url, **bearer(editor))
    assert refused.status_code == 403 and "delete_document" in refused.content.decode()


def test_holds_anything():
    assert token_groups.holds_anything(SimpleNamespace(get_all_permissions=lambda: {"a.b"}))
    assert not token_groups.holds_anything(SimpleNamespace(get_all_permissions=set))
