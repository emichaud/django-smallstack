"""View as, Test Lab evaluation 56 round 2 (gate H3).

H3-1: a session write to an API route while viewing is refused as JSON (the
error envelope, 403), whatever the route's path, not with a 302 to the Referer
that a browser ``fetch`` follows to a 200 page and takes for success.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.access import view_as
from apps.calendar.models import Event

pytestmark = pytest.mark.django_db

User = get_user_model()
REFERER = "http://testserver/smallstack/calendar/"


@pytest.fixture
def viewing(client):
    admin = User.objects.create_superuser("v56-admin", password="x")
    alice = User.objects.create_user("v56-alice", password="x")
    client.force_login(admin)
    assert client.post(reverse("access:view_as", args=[alice.pk])).status_code == 302
    assert view_as.SESSION_KEY in client.session
    return alice


@pytest.mark.parametrize(
    "path",
    [
        "/smallstack/api/calendar/events/",
        "/smallstack/dashboards/api/metrics/x/entries/",
        "/smallstack/datasets/x/series/",  # an API route with no /api/ in its path
        "/mcp",
    ],
)
@pytest.mark.parametrize("accept", [None, "*/*"])
def test_a_session_write_to_an_api_route_is_refused_as_json(client, viewing, path, accept):
    extra = {"HTTP_REFERER": REFERER}
    if accept:
        extra["HTTP_ACCEPT"] = accept
    before = Event.objects.count()

    response = client.post(path, data=json.dumps({"title": "x"}), content_type="application/json", **extra)

    assert response.status_code == 403, (path, response.status_code, response.get("Location"))
    assert response["Content-Type"].startswith("application/json")
    body = response.json()
    assert body["error"]["code"] == "not_permitted"
    assert "v56-alice" in body["error"]["message"]
    assert Event.objects.count() == before


def test_a_page_form_post_still_goes_back_to_the_page(client, viewing):
    response = client.post(reverse("profile"), {"display_name": "x"}, HTTP_REFERER=REFERER)

    assert response.status_code == 302
    assert response["Location"] == REFERER
