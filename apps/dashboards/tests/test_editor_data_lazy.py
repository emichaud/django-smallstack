"""Edit mode's data is fetched when arranging opens, not written into every view (page-experience PX-4).

The dashboard page carried ``#dash-editor-data`` for whoever could edit it: the
layout, every card type with its options, the metrics, saved cards, widgets and
channels (18 KB of JSON on /smallstack/), on every view, though only arranging
and Add card read it. The page now says where to fetch it (``data-editor-url``)
and keeps the layout's version as drawn (``data-layout-version``, which the save
sends back); ``DashboardEditorView`` answers it to an editor only.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.boards import layout_version
from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

User = get_user_model()
NOTE = {"id": "n1", "type": "text", "options": {"markdown": "hello"}, "x": 0, "y": 0, "w": 3, "h": 2}
EDITOR = "/smallstack/dashboards/d/lazy-data/editor/"


@pytest.fixture
def board():
    d = Dashboard(name="Lazy", slug="lazy-data", layout=[NOTE])
    d.save()
    return d


def test_an_editor_gets_where_to_fetch_it_not_the_data(client, board) -> None:
    client.force_login(User.objects.create_user("lazy-data-staff", password="x", is_staff=True))
    html = client.get("/smallstack/dashboards/d/lazy-data/", SERVER_NAME="localhost").content.decode()
    assert "dash-editor-data" not in html
    assert f'data-editor-url="{EDITOR}"' in html
    assert f'data-layout-version="{layout_version(board.layout)}"' in html


def test_the_editor_data_is_answered_to_an_editor(client, board) -> None:
    client.force_login(User.objects.create_user("lazy-data-staff2", password="x", is_staff=True))
    resp = client.get(EDITOR, SERVER_NAME="localhost")
    assert resp.status_code == 200 and resp["Content-Type"] == "application/json"
    data = resp.json()
    assert [c["id"] for c in data["layout"]] == ["n1"]
    assert data["version"] == layout_version(board.layout)
    assert {"types", "components", "metrics", "widgets", "channels", "idle_senders"} <= set(data)


def test_a_viewer_never_gets_it(client, board) -> None:
    client.force_login(User.objects.create_user("lazy-data-viewer", password="x"))
    html = client.get("/smallstack/dashboards/d/lazy-data/", SERVER_NAME="localhost").content.decode()
    assert "dash-editor-data" not in html and "data-editor-url" not in html
    resp = client.get(EDITOR, SERVER_NAME="localhost")
    assert resp.status_code == 403 and "layout" not in resp.json()


def test_signed_out_gets_the_login_page(client, board) -> None:
    resp = client.get(EDITOR, SERVER_NAME="localhost")
    assert resp.status_code == 302 and "/login/" in resp["Location"]


def test_the_staff_home_doesnt_carry_it_either(admin_client) -> None:
    html = admin_client.get("/smallstack/", SERVER_NAME="localhost").content.decode()
    assert "dash-editor-data" not in html
    url = html.split('data-editor-url="', 1)[1].split('"', 1)[0]
    assert admin_client.get(url, SERVER_NAME="localhost").json()["layout"]
