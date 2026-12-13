"""The dashboard paints its cards where gridstack will put them (page-experience PX-8).

Gridstack's CSS stacks every card at the top with no height until its deferred
script runs; when it did, the grid grew and the footer jumped (CLS 0.087 on a
phone). The page now carries each card's place, so a CSS grid lays it out the
same way first; and the cards come in reading order, the order gridstack stacks
them in one column.
"""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model

from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db

User = get_user_model()


def _note(cid: str, x: int, y: int, w: int = 3, h: int = 2) -> dict:
    return {"id": cid, "type": "text", "options": {"markdown": cid}, "x": x, "y": y, "w": w, "h": h}


def _items(client) -> list[tuple[str, str]]:
    client.force_login(User.objects.create_user("gfp-viewer", password="x"))
    html = client.get("/smallstack/dashboards/d/gfp/").content.decode()
    return re.findall(r'<div class="grid-stack-item" gs-id="([^"]+)"[^>]*style="([^"]*)"', html)


def test_cards_come_in_reading_order_with_their_grid_place(client) -> None:
    # Stored out of order: a wide banner last, a second-row card before a first-row one.
    Dashboard(
        name="GFP",
        slug="gfp",
        layout=[_note("right", 6, 1), _note("left", 0, 1), _note("below", 0, 3, w=6), _note("banner", 0, 0, w=12, h=1)],
    ).save()
    items = _items(client)
    assert [cid for cid, _ in items] == ["banner", "left", "right", "below"]
    style = dict(items)["right"]
    # 1-based grid lines for CSS grid; width and height in grid units.
    assert "--dash-x: 7;" in style and "--dash-y: 2;" in style
    assert "--dash-w: 3;" in style and "--dash-h: 2;" in style


def test_stored_order_is_left_alone(client) -> None:
    """Only the page is sorted: the stored layout (and the editor's copy) keep their order."""
    layout = [_note("b", 3, 0), _note("a", 0, 0)]
    Dashboard(name="GFP", slug="gfp", layout=layout).save()
    _items(client)
    assert [c["id"] for c in Dashboard.objects.get(slug="gfp").layout] == ["b", "a"]
