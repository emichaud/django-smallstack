"""The first paint puts cards where gridstack will (main review T1-1).

Until gridstack's deferred script runs, a CSS grid lays the dashboard out from
each card's ``--dash-x/y/w/h``. Gridstack (``float: false``) then packs every
card up into any empty rows above it. A stored layout with a gap (a card removed
from the card menu leaves the others "exactly as stored") was painted with the
gap and then pulled up: CLS 0.089 at 1280 px. The page now sends the packed
rows, computed the way gridstack packs them; the stored layout is untouched."""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory

from apps.dashboards.boards import board_embed, packed_rows
from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db


def _note(cid, x, y, w, h):
    return {"id": cid, "type": "text", "options": {"markdown": cid}, "x": x, "y": y, "w": w, "h": h}


GAPPED = [_note("a", 0, 0, 12, 2), _note("c", 0, 6, 6, 3), _note("d", 6, 6, 6, 3)]  # b (y 2, h 4) was removed


def test_rows_pack_up_as_gridstack_packs_them():
    assert packed_rows(GAPPED) == {"a": 0, "c": 2, "d": 2}
    # A card that fits beside a taller one climbs only as far as nothing is in its way.
    layout = [_note("t", 0, 0, 6, 6), _note("r", 6, 3, 6, 2), _note("u", 0, 9, 12, 1)]
    assert packed_rows(layout) == {"t": 0, "r": 0, "u": 6}
    # The first card goes to the top even if it starts lower; compact layouts are left alone.
    assert packed_rows([_note("x", 3, 4, 3, 2)]) == {"x": 0}
    compact = [_note("p", 0, 0, 4, 2), _note("q", 4, 0, 4, 3), _note("s", 0, 2, 4, 2)]
    assert packed_rows(compact) == {"p": 0, "q": 0, "s": 2}


def test_the_page_and_an_embed_paint_the_packed_rows():
    user = get_user_model().objects.create_user("fp-staff", password="x", is_staff=True)
    d = Dashboard(name="Gap", slug="gap", layout=[_note("a", 0, 0, 12, 2)])
    d.save()
    Dashboard.objects.filter(pk=d.pk).update(layout=GAPPED)  # as remove_card leaves it
    client = Client()
    client.force_login(user)
    html = client.get("/smallstack/dashboards/d/gap/").content.decode()
    ys = dict(re.findall(r'gs-id="(\w+)" gs-x="\d+" gs-y="(\d+)"', html))
    assert ys == {"a": "0", "c": "2", "d": "2"}
    assert "--dash-y: 3;" in html and "--dash-y: 7;" not in html  # 1-based CSS rows
    request = RequestFactory().get("/")
    request.user = user
    embed = board_embed(Dashboard.objects.get(slug="gap"), request)
    assert {c["id"]: c["y"] for c in embed["cells"]} == {"a": 0, "c": 2, "d": 2}
    assert [c["y"] for c in Dashboard.objects.get(slug="gap").layout] == [0, 6, 6]  # stored as it was
