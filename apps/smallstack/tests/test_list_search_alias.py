"""REST lists take ``?search=`` as ``?q=``, and refuse what they'd ignore (T2-12).

``?search=drill`` answered every row (12) while ``?q=drill`` answered 1: the
parameter was dropped without a word, and so were ``?sort=``, ``?per_page=`` and a
search on a list that has no search fields. ``?limit=`` is an alias of
``?page_size=`` (the MCP ``list_*`` tools' name for it; evaluation 56 H1-1, H1-8).
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client

from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

METRICS = "/smallstack/api/dashboards/metrics/"


@pytest.fixture
def rest():
    admin = get_user_model().objects.create_superuser("srch-admin", "s@example.com", "pw")
    call_command("seed_dashboards", verbosity=0)
    return Client(headers={"authorization": f"Bearer {APIToken.create_token(user=admin, name='srch')[1]}"})


def _ids(resp):
    assert resp.status_code == 200, resp.json()
    return sorted(r["id"] for r in resp.json()["results"])


def test_search_is_an_alias_of_q(rest):
    everything = _ids(rest.get(METRICS, {"page_size": 100}))
    by_q = _ids(rest.get(METRICS, {"q": "error", "page_size": 100}))
    assert 0 < len(by_q) < len(everything)
    assert _ids(rest.get(METRICS, {"search": "error", "page_size": 100})) == by_q


def test_users_list_takes_search_too(rest):
    get_user_model().objects.create_user("findable-zed", password="pw")
    admin = get_user_model().objects.get(username="srch-admin")
    raw = APIToken.create_token(admin, name="srch-auth", access_level="auth")[1]
    resp = Client(headers={"authorization": f"Bearer {raw}"}).get("/api/auth/users/", {"search": "findable"})
    names = [u["username"] for u in resp.json()["results"]]
    assert names == ["findable-zed"]


@pytest.mark.parametrize(
    ("param", "right"), [("sort", "ordering"), ("order_by", "ordering"), ("per_page", "page_size")]
)
def test_a_misspelt_parameter_is_refused_with_the_right_name(rest, param, right):
    resp = rest.get(METRICS, {param: "name"})
    assert resp.status_code == 400
    assert f"'{param}' (use '{right}')" in resp.json()["errors"]["__all__"][0]


def test_limit_is_an_alias_of_page_size(rest):
    everything = _ids(rest.get(METRICS, {"page_size": 100}))
    assert len(everything) > 3
    by_page_size = _ids(rest.get(METRICS, {"page_size": 3}))
    resp = rest.get(METRICS, {"limit": 3})
    assert len(by_page_size) == 3 and _ids(resp) == by_page_size
    # page_size wins when both are sent
    assert len(_ids(rest.get(METRICS, {"limit": 3, "page_size": 5}))) == 5


def test_users_list_takes_limit_too(rest):
    admin = get_user_model().objects.get(username="srch-admin")
    for n in range(4):
        get_user_model().objects.create_user(f"lim-{n}", password="pw")
    raw = APIToken.create_token(admin, name="lim-auth", access_level="auth")[1]
    resp = Client(headers={"authorization": f"Bearer {raw}"}).get("/api/auth/users/", {"limit": 2})
    assert resp.status_code == 200 and len(resp.json()["results"]) == 2


def test_searching_a_list_with_no_search_is_refused(rest, monkeypatch):
    from apps.dashboards.views import MetricCRUDView

    monkeypatch.setattr(MetricCRUDView, "search_fields", [])
    resp = rest.get(METRICS, {"q": "error"})
    assert resp.status_code == 400 and "no search" in resp.json()["errors"]["__all__"][0]


def test_the_schema_documents_the_alias(rest):
    params = rest.get("/api/schema/openapi.json").json()["paths"][METRICS]["get"]["parameters"]
    assert {"q", "search", "limit"} <= {p["name"] for p in params}
