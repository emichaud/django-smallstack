"""A renamed slug's old address redirects to the new one (REF26).

Changing a dashboard's slug (or a report's, goal list's, playlist's) left every
link and script holding the old one at a 404. The pages and the JSON routes
now redirect a request for the old slug to the same route under the current
one — for whoever may open the row, and no one else.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.dashboards.models import Dashboard, GoalList, RenamedSlug, Report
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture
def admin():
    return User.objects.create_superuser("rn-admin", "rn@example.com", "pw")


@pytest.fixture
def rest(admin):
    return Client(headers={"authorization": f"Bearer {APIToken.create_token(user=admin, name='rn')[1]}"})


@pytest.fixture
def board(rest):
    resp = rest.post(
        "/smallstack/api/dashboards/boards/",
        json.dumps({"name": "Old name", "slug": "old-board", "visibility": "personal"}),
        content_type="application/json",
    )
    assert resp.status_code == 201, resp.content
    return Dashboard.objects.get(pk=resp.json()["id"])


def _rename(rest, board, slug):
    resp = rest.patch(f"/smallstack/api/dashboards/boards/{board.pk}/", json.dumps({"slug": slug}), "application/json")
    assert resp.status_code == 200, resp.json()
    assert Dashboard.objects.get(pk=board.pk).slug == slug


def test_the_old_page_and_json_routes_redirect_to_the_new_slug(rest, admin, board):
    _rename(rest, board, "new-board")
    page = Client()
    page.force_login(admin)
    resp = page.get("/smallstack/dashboards/d/old-board/?period=7d")
    assert resp.status_code == 302
    assert resp["Location"] == "/smallstack/dashboards/d/new-board/?period=7d"
    assert page.get(resp["Location"]).status_code == 200

    resp = rest.get("/smallstack/dashboards/api/boards/old-board/values/")
    assert resp.status_code == 302
    assert resp.json() == {"slug": "new-board", "location": "/smallstack/dashboards/api/boards/new-board/values/"}
    followed = rest.get("/smallstack/dashboards/api/boards/old-board/values/", follow=True)
    assert followed.status_code == 200 and followed.json()["slug"] == "new-board"


def test_a_write_to_the_old_address_keeps_its_method(rest, board):
    rest.post(
        f"/smallstack/dashboards/api/boards/{board.slug}/cells/",
        json.dumps({"id": "k1", "type": "metric", "dataset": "smallstack_users", "agg": "count", "title": "U"}),
        "application/json",
    )
    _rename(rest, board, "new-board")
    resp = rest.patch("/smallstack/dashboards/api/boards/old-board/cells/k1/", json.dumps({"x": 3}), "application/json")
    assert resp.status_code == 307
    assert resp["Location"] == "/smallstack/dashboards/api/boards/new-board/cells/k1/"


def test_renamed_twice_goes_to_the_current_slug_and_a_new_owner_of_the_old_slug_wins(rest, board):
    _rename(rest, board, "second")
    _rename(rest, board, "third")
    assert rest.get("/smallstack/dashboards/api/boards/old-board/values/")["Location"].endswith("/third/values/")
    assert rest.get("/smallstack/dashboards/api/boards/second/values/")["Location"].endswith("/third/values/")
    # Another dashboard takes the first address: it answers, not the redirect.
    other = rest.post(
        "/smallstack/api/dashboards/boards/",
        json.dumps({"name": "Other", "slug": "old-board", "visibility": "personal"}),
        content_type="application/json",
    )
    assert other.status_code == 201, other.json()
    resp = rest.get("/smallstack/dashboards/api/boards/old-board/values/")
    assert resp.status_code == 200 and resp.json()["slug"] == "old-board"
    assert not RenamedSlug.objects.filter(old_slug="old-board").exists()


def test_no_redirect_for_someone_who_cant_open_it(rest, board):
    _rename(rest, board, "new-board")
    stranger = User.objects.create_user("rn-stranger", password="pw", is_staff=False)
    page = Client()
    page.force_login(stranger)
    resp = page.get("/smallstack/dashboards/d/old-board/")
    assert resp.status_code == 404
    assert b"new-board" not in resp.content


def test_deleting_the_row_forgets_its_old_addresses(rest, board):
    _rename(rest, board, "new-board")
    assert rest.delete(f"/smallstack/api/dashboards/boards/{board.pk}/").status_code == 204
    assert rest.get("/smallstack/dashboards/api/boards/old-board/values/").status_code == 404
    assert not RenamedSlug.objects.exists()


def test_reports_and_goal_lists_too(admin):
    page = Client()
    page.force_login(admin)
    report = Report.objects.create(name="R", slug="old-report", owner=admin)
    report.slug = "new-report"
    report.save()
    assert page.get("/smallstack/dashboards/r/old-report/")["Location"] == "/smallstack/dashboards/r/new-report/"
    goals = GoalList.objects.create(name="G", slug="old-goals", owner=admin)
    goals.slug = "new-goals"
    goals.save()
    assert page.get("/smallstack/dashboards/g/old-goals/")["Location"] == "/smallstack/dashboards/g/new-goals/"
