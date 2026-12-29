"""Every paged or sorted list orders without ties, so its pages are disjoint and
cover every row once (evaluation 56, P1-7).

An order with ties (``Meta.ordering = ["name"]``, ``?ordering=status``) is only a
partial order. Postgres may return tied rows in a different order for each
page's LIMIT/OFFSET query, so paging a REST list repeated some rows and never
showed others (41 metrics paged by ``source`` → 29 distinct); SQLite happens to
keep ties stable, which hid it. The primary key now goes last as the tiebreaker.

Two kinds of test:

* **the walk** (backend-neutral, deterministic): every REST list endpoint, by
  default and by each of its ordering fields, and every generated MCP list tool
  likewise, plus a CRUD page, a dataset's rows and the dashboards index, issue a
  paged query whose ORDER BY ends in the primary key;
* **the data** (the repro): 30 blogs with one name, paged two at a time over
  REST, come back once each by default and by a tied ``?ordering=``.
"""

from __future__ import annotations

import re

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext, isolate_apps
from django.urls import reverse

from apps.smallstack.models import APIToken
from apps.smallstack.pagination import TotalOrderPaginator, total_order

pytestmark = pytest.mark.django_db

#: An unusual page size, so the paged query is the one with this LIMIT.
_PAGE = 37


class _Capture(CaptureQueriesContext):
    """``CaptureQueriesContext`` that starts from an empty query log.

    ``connection.queries_log`` is a deque capped at 9000 entries, and
    ``CaptureQueriesContext`` slices it by index: once one test's walk has run
    9000 queries the indices stop moving and every capture is empty ("no paged
    query seen"). A project with more list endpoints than SmallStack's own
    reaches that inside a single walk, so each capture clears the log first.
    """

    def __enter__(self):
        self.connection.queries_log.clear()
        return super().__enter__()


def _top_level(sql: str, keyword: str) -> list[int]:
    """Offsets of *keyword* in *sql* outside parentheses and quotes."""
    found, depth, quote = [], 0, ""
    i = 0
    while i < len(sql):
        ch = sql[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and sql.startswith(keyword, i):
            found.append(i)
        i += 1
    return found


def _tables() -> dict[str, object]:
    return {m._meta.db_table: m for m in apps.get_models()}


def _paged_orderings(queries, limit: int = _PAGE) -> list[tuple[str, str, str, bool]]:
    """``(table, pk column, ORDER BY clause, grouped)`` of each top-level SELECT … LIMIT *limit*."""
    tables = _tables()
    out = []
    for q in queries:
        sql = q["sql"]
        if not sql.lstrip().upper().startswith("SELECT") or not re.search(rf"\bLIMIT {limit}\b", sql):
            continue
        froms = _top_level(sql, " FROM ")
        orders = _top_level(sql, " ORDER BY ")
        limits = _top_level(sql, " LIMIT ")
        if not froms or not limits:
            continue
        table = re.match(r' FROM "([^"]+)"', sql[froms[0] :])
        if not table or table.group(1) not in tables:
            continue
        model = tables[table.group(1)]
        clause = sql[orders[-1] : limits[-1]] if orders else ""
        out.append((table.group(1), model._meta.pk.column, clause, bool(_top_level(sql, " GROUP BY "))))
    return out


def _assert_pk_last_resort(queries, where: str) -> None:
    paged = _paged_orderings(queries)
    assert paged, f"{where}: no paged query seen"
    for table, pk, clause, _ in paged:
        assert f'"{table}"."{pk}"' in clause, f"{where}: pages {table} by {clause.strip() or '(no order)'}, no pk"


@pytest.fixture
def superuser():
    return get_user_model().objects.create_superuser("p17-admin", "p17@example.test", "pw")


@pytest.fixture
def api(superuser):
    raw = APIToken.create_token(user=superuser, name="p17", access_level="staff")[1]
    return Client(headers={"authorization": f"Bearer {raw}"}, raise_request_exception=False)


def _rest_lists():
    from apps.smallstack.api import _api_registry

    seen, out = set(), []
    for cfg, name in _api_registry:
        url = reverse(name)
        if url in seen:
            continue
        seen.add(url)
        fields = sorted(set(cfg._get_list_fields()) | set(getattr(cfg, "api_extra_fields", [])))
        out.append((url, fields))
    return out


def test_every_rest_list_pages_in_a_total_order(api):
    checked = 0
    for url, fields in _rest_lists():
        for ordering in ["", *fields, *(f"-{f}" for f in fields)]:
            with _Capture(connection) as ctx:
                resp = api.get(url, {"page_size": _PAGE, **({"ordering": ordering} if ordering else {})})
            if resp.status_code != 200:
                continue
            _assert_pk_last_resort(ctx.captured_queries, f"GET {url}?ordering={ordering}")
            checked += 1
    assert checked > 100  # the walk reached the lists (a few dozen endpoints × their fields)


def _mcp_list_tools():
    """``(tool name, its CRUDView)`` for each generated ``list_*`` tool."""
    from apps.mcp.server import TOOL_REGISTRY
    from apps.smallstack.crud import CRUDView

    def slug(value) -> str:
        return str(value).lower().replace(" ", "_").replace("/", "_").replace("-", "_")

    views: dict[str, object] = {}
    for view_cls in list(CRUDView._registry.values()):
        if not getattr(view_cls, "enable_mcp", False) or view_cls.model is None:
            continue
        base = slug(view_cls.mcp_plural or view_cls.url_base or view_cls.model._meta.verbose_name_plural)
        views.setdefault(f"list_{base}", view_cls)
    return [(name, views[name]) for name in sorted(TOOL_REGISTRY) if name in views]


def test_every_mcp_list_tool_pages_in_a_total_order(superuser):
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context

    tools = _mcp_list_tools()
    assert len(tools) > 10
    checked = 0
    token = set_context(ToolContext(user=superuser, token=None))
    try:
        for name, view_cls in tools:
            fields = sorted(set(view_cls._get_list_fields()) | set(getattr(view_cls, "api_extra_fields", [])))
            for ordering in ["", *fields, *(f"-{f}" for f in fields)]:
                args = {"limit": _PAGE, **({"ordering": ordering} if ordering else {})}
                with _Capture(connection) as ctx:
                    result = TOOL_HANDLERS[name](args)
                if not isinstance(result, dict) or result.get("error"):
                    continue
                _assert_pk_last_resort(ctx.captured_queries, f"{name}(ordering={ordering!r})")
                checked += 1
    finally:
        reset_context(token)
    assert checked > 50


def _html_pages(client, url: str, table: str, limit: int, params: dict) -> None:
    with _Capture(connection) as ctx:
        resp = client.get(url, params)
    assert resp.status_code == 200, url
    paged = [p for p in _paged_orderings(ctx.captured_queries, limit=limit) if p[0] == table]
    assert paged, f"{url} {params}: didn't page {table}"
    for _, pk, clause, _ in paged:
        assert f'"{table}"."{pk}"' in clause, f"{url} {params}: {clause}"


@pytest.mark.parametrize("ordering", ["", "name", "-name"])
def test_a_crud_page_and_the_dashboards_index_page_in_a_total_order(superuser, ordering):
    from apps.blog.models import Blog
    from apps.dashboards.models import Dashboard

    # More rows than a page, or the paginator trims the last page's LIMIT to the count.
    _blogs(superuser)
    Dashboard.objects.bulk_create([Dashboard(slug=f"same-{i}", name="Same", owner=superuser) for i in range(30)])
    client = Client()
    client.force_login(superuser)
    params = {"ordering": ordering} if ordering else {}
    _html_pages(client, "/smallstack/blog/blogs/", Blog._meta.db_table, 25, params)
    _html_pages(client, reverse("dashboards_mine"), Dashboard._meta.db_table, 25, {**params, "per_page": 25})


def _blogs(owner, n=30) -> set[int]:
    from apps.blog.models import Blog

    Blog.objects.bulk_create(
        [Blog(name="Same", slug=f"same-{i}", owner=owner, visibility=Blog.Visibility.PUBLIC) for i in range(n)]
    )
    return set(Blog.objects.values_list("pk", flat=True))


@pytest.mark.parametrize("ordering", ["", "name", "-name", "visibility"])
def test_paging_tied_rows_over_rest_shows_each_once(api, superuser, ordering):
    expected = _blogs(superuser)
    seen: list[int] = []
    page = 1
    while True:
        params = {"page_size": 2, "page": page, **({"ordering": ordering} if ordering else {})}
        resp = api.get("/smallstack/api/blog/blogs/", params)
        assert resp.status_code == 200, resp.content
        body = resp.json()
        seen += [row["id"] for row in body["results"]]
        if not body["next"]:
            break
        page += 1
    assert len(seen) == len(set(seen)), f"rows repeated across pages: {sorted(seen)}"
    assert set(seen) == expected


def test_total_order_appends_the_pk_in_the_first_terms_direction():
    from django.db.models import Count

    from apps.blog.models import Blog

    assert total_order(Blog.objects.all()).query.order_by == ("name", "pk")
    assert total_order(Blog.objects.order_by("-created_at", "name")).query.order_by == ("-created_at", "name", "-pk")
    assert total_order(Blog.objects.order_by("name", "-id")).query.order_by == ("name", "-id")
    assert total_order(Blog.objects.order_by("?")).query.order_by == ("?",)
    # A grouped .values() has no pk to add: its own columns break the tie.
    grouped = Blog.objects.values("visibility").annotate(n=Count("pk")).order_by("-n")
    assert total_order(grouped).query.order_by == ("-n", "visibility")
    assert total_order([3, 1, 2]) == [3, 1, 2]


@isolate_apps("apps.smallstack")
def test_total_order_tie_breaks_a_one_to_one_pk_by_its_column():
    """Ordering by a OneToOneField primary key's *name* follows the related
    model's Meta.ordering (non-unique), so the pk column still goes last."""
    from django.db import models

    class Parent(models.Model):
        played_on = models.DateField()

        class Meta:
            ordering = ["played_on"]

    class Child(models.Model):
        parent = models.OneToOneField(Parent, on_delete=models.CASCADE, primary_key=True)

    assert total_order(Child.objects.order_by("parent")).query.order_by == ("parent", "pk")
    assert total_order(Child.objects.order_by("-parent")).query.order_by == ("-parent", "-pk")
    assert total_order(Child.objects.order_by("parent_id")).query.order_by == ("parent_id",)
    assert total_order(Child.objects.order_by("pk")).query.order_by == ("pk",)


def test_the_paginator_pages_tied_rows_once(superuser):
    from apps.blog.models import Blog

    expected = _blogs(superuser, n=12)
    paginator = TotalOrderPaginator(Blog.objects.all(), 5)
    seen = [b.pk for number in paginator.page_range for b in paginator.page(number).object_list]
    assert sorted(seen) == sorted(expected)


def test_dataset_rows_page_in_a_total_order(superuser):
    from django.test import RequestFactory

    from apps.datasets.core import get_dataset
    from apps.datasets.registry import all_defs

    request = RequestFactory().get("/")
    request.user = superuser
    checked = 0
    for d in all_defs(dynamic=False):
        if ".tests." in getattr(d.fn, "__module__", ""):
            continue
        ds = get_dataset(d.key)
        if ds is None:
            continue
        for ordering in ["", *ds.column_names()[:4]]:
            with _Capture(connection) as ctx:
                ds.rows(ordering=ordering, limit=_PAGE, request=request)
            for table, pk, clause, grouped in _paged_orderings(ctx.captured_queries):
                if grouped:
                    continue  # a grouped dataset's rows are unique per group; its columns break ties
                assert f'"{table}"."{pk}"' in clause, f"dataset {d.key} ordering={ordering!r}: {clause}"
            checked += 1
    assert checked > 10
