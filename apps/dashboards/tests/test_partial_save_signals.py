"""A partial dashboard save (a form writing only the columns it changed: Z1-1)
and the dashboard's save signals (Q1-2). The signals assumed every save wrote
the whole row: a settings save racing a picture upload deleted the new picture's
file while the row still named it, and a layout write racing an address change
pointed playlists back at the old, gone address. The other write lands between
the form's checks and its save, deterministically (Q1's det_signals.py)."""

from __future__ import annotations

import io
import json
import os

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.dashboards import forms as dashboard_forms
from apps.dashboards.boards import set_picture
from apps.dashboards.models import Dashboard, Playlist
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()


def _png() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 120, 200)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def board(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    layout = [
        {"id": "c1", "type": "text", "options": {"markdown": "one"}, "x": 0, "y": 0, "w": 3, "h": 2},
        {"id": "c2", "type": "text", "options": {"markdown": "two"}, "x": 3, "y": 0, "w": 3, "h": 2},
    ]
    d = Dashboard(name="Q1 race", slug="q1-race", layout=layout)
    d.save()
    return d


@pytest.fixture
def admin():
    return User.objects.create_user("q1-admin", password="x", is_staff=True, is_superuser=True)


def _meanwhile(monkeypatch, action):
    original = dashboard_forms.DashboardForm.clean
    done = {"once": False}

    def clean(self):
        cleaned = original(self)
        if not done["once"]:
            done["once"] = True
            action()
        return cleaned

    monkeypatch.setattr(dashboard_forms.DashboardForm, "clean", clean)


def test_a_settings_save_racing_a_picture_upload_keeps_the_new_picture_and_its_file(
    board, admin, monkeypatch, django_capture_on_commit_callbacks
):
    def upload():
        out = set_picture(Dashboard.objects.get(pk=board.pk), SimpleUploadedFile("q1.png", _png()), "a picture")
        assert "error" not in out, out

    _meanwhile(monkeypatch, upload)
    page = Client()
    page.force_login(admin)
    data = {
        "name": "Q1 race",
        "description": "desc after pic",
        "cover_alt": "",
        "default_period": "",
        "refresh_seconds": "",
        "visibility": "shared",
        "tags": "",
    }
    # The file deletion waits for the commit: run what the commit would run.
    with django_capture_on_commit_callbacks(execute=True):
        resp = page.post(f"/smallstack/dashboards/boards/{board.pk}/edit/", data)
    assert resp.status_code in (200, 302)
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.description == "desc after pic"
    assert stored.cover_image.name and os.path.exists(stored.cover_image.path), stored.cover_image.name


def test_a_layout_write_racing_an_address_change_leaves_playlists_at_the_new_address(board, admin, monkeypatch):
    Playlist.objects.create(name="Q1 pl", slug="q1-pl", items=[{"dashboard": "q1-race"}])

    def move():
        moved = Dashboard.objects.get(pk=board.pk)
        moved.slug = "q1-moved"
        moved.save()  # a whole-row save: playlists follow it to q1-moved

    _meanwhile(monkeypatch, move)
    raw = APIToken.create_token(user=admin, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    read = rest.get(f"/smallstack/api/dashboards/boards/{board.pk}/").json()
    layout = [{**c, "title": "AGENT"} if c["id"] == "c2" else c for c in read["layout"]]
    resp = rest.patch(
        f"/smallstack/api/dashboards/boards/{board.pk}/",
        json.dumps({"layout": layout, "version": read["version"]}),
        "application/json",
    )
    assert resp.status_code == 200, resp.json()
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.slug == "q1-moved" and stored.cell("c2")["title"] == "AGENT"
    assert Playlist.objects.get(slug="q1-pl").items == [{"dashboard": "q1-moved"}]


def test_a_picture_upload_writes_only_the_picture(board):
    # The picture route read the row, then wrote all of it: a settings change that
    # landed in between was undone (Q1's SPIC/SDPIC pairs). It writes only its columns.
    stale = Dashboard.objects.get(pk=board.pk)
    Dashboard.objects.filter(pk=board.pk).update(name="Renamed meanwhile", description="desc meanwhile")
    out = set_picture(stale, SimpleUploadedFile("q1.png", _png()), "alt text")
    assert "error" not in out, out
    stored = Dashboard.objects.get(pk=board.pk)
    assert (stored.name, stored.description, stored.cover_alt) == ("Renamed meanwhile", "desc meanwhile", "alt text")
    assert stored.cover_image.name and os.path.exists(stored.cover_image.path)


def test_make_a_unique_copy_writes_only_its_card(board):
    # Q1-3: the copy read the row and wrote all of it, undoing a layout or settings
    # change made meanwhile. It now reads the row under the lock and writes only the layout.
    from apps.dashboards.boards import make_card_unique

    stale = Dashboard.objects.get(pk=board.pk)
    Dashboard.objects.filter(pk=board.pk).update(
        name="Renamed meanwhile",
        layout=[{**c, "title": "AGENT"} if c["id"] == "c1" else c for c in stale.layout],
    )
    make_card_unique(stale, "c2", None)
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.name == "Renamed meanwhile" and stored.cell("c1")["title"] == "AGENT"


def test_editing_a_saved_card_refreshes_boards_without_undoing_their_settings(board, admin, monkeypatch):
    # Q2-4: a saved card's edit re-saved each board placing it as a whole row from
    # an unlocked read, undoing a settings change that landed in between.
    from apps.dashboards import signals as dashboard_signals
    from apps.dashboards.models import Component

    comp = Component(key="q24-card", name="Q24", type="text", options={"markdown": "v1"})
    comp.save()
    Dashboard.objects.filter(pk=board.pk).update(
        layout=[*board.layout, {"id": "k1", "component": "q24-card", "x": 6, "y": 0, "w": 3, "h": 2}]
    )
    Dashboard.objects.get(pk=board.pk).save()  # expand the placement as a real save would
    original = dashboard_signals._boards_placing

    def placing(key):
        boards = original(key)  # read now...
        Dashboard.objects.filter(pk=board.pk).update(name="Renamed meanwhile", owner=admin)  # ...changed after
        return boards

    monkeypatch.setattr(dashboard_signals, "_boards_placing", placing)
    raw = APIToken.create_token(user=admin, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    resp = rest.patch(
        f"/smallstack/api/dashboards/components/{comp.pk}/",
        json.dumps({"options": {"markdown": "v2"}}),
        "application/json",
    )
    assert resp.status_code == 200, resp.json()
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.name == "Renamed meanwhile" and stored.owner == admin  # the settings change stays
    assert stored.cell("k1")["options"]["markdown"] == "v2"  # and the copy was refreshed


def test_editing_a_saved_card_while_a_board_showing_it_is_deleted_is_not_a_500(board, admin, monkeypatch):
    # Q3-2: the refresh re-read a board by pk; one deleted meanwhile was a DoesNotExist (500).
    from apps.dashboards import signals as dashboard_signals
    from apps.dashboards.models import Component

    comp = Component(key="q32-card", name="Q32", type="text", options={"markdown": "v1"})
    comp.save()
    other = Dashboard(name="Gone soon", slug="q32-gone", layout=[{"id": "k1", "component": "q32-card"}])
    other.save()
    original = dashboard_signals._boards_placing

    def placing(key):
        boards = original(key)
        Dashboard.objects.filter(pk=other.pk).delete()  # deleted after the read
        return boards

    monkeypatch.setattr(dashboard_signals, "_boards_placing", placing)
    raw = APIToken.create_token(user=admin, name="t", access_level="staff")[1]
    rest = Client(headers={"authorization": f"Bearer {raw}"})
    resp = rest.patch(
        f"/smallstack/api/dashboards/components/{comp.pk}/",
        json.dumps({"options": {"markdown": "v2"}}),
        "application/json",
    )
    assert resp.status_code == 200, resp.content[:300]


def test_deleting_a_metric_takes_its_cards_without_undoing_a_settings_change(board, admin):
    # Q3-4: detach_metric re-saved each board as a whole row from its own read.
    from django.db.models.signals import pre_save

    from apps.dashboards.models import Metric

    m = Metric(key="q34-metric", name="Q34", dataset="smallstack_requests", agg="count")
    m.save()
    stored = Dashboard.objects.get(pk=board.pk)
    stored.layout = [
        *stored.layout,
        {"id": "m1", "type": "metric", "metric": "q34-metric", "x": 6, "y": 0, "w": 3, "h": 2},
    ]
    stored.save()
    fired = {"once": False}

    def settings_change_lands(sender, instance, **kwargs):
        if not fired["once"] and instance.pk == board.pk:
            fired["once"] = True  # between the board's read and its write
            Dashboard.objects.filter(pk=board.pk).update(name="Renamed meanwhile")

    pre_save.connect(settings_change_lands, sender=Dashboard, dispatch_uid="q34")
    try:
        raw = APIToken.create_token(user=admin, name="t", access_level="staff")[1]
        rest = Client(headers={"authorization": f"Bearer {raw}"})
        assert rest.delete(f"/smallstack/api/dashboards/metrics/{m.pk}/").status_code in (200, 204)
    finally:
        pre_save.disconnect(dispatch_uid="q34", sender=Dashboard)
    after = Dashboard.objects.get(pk=board.pk)
    assert after.cell("m1") is None and after.name == "Renamed meanwhile"


def test_a_save_that_doesnt_write_the_layout_doesnt_check_it(board, monkeypatch):
    # Q3-3: a settings save raced a metric's delete: inside the save, the layout it
    # had just read named the metric, the row it compared with no longer did, and the
    # check refused a layout the save wasn't even writing (a 500 from the page).
    from apps.dashboards.models import Metric

    gone = {"id": "g1", "type": "metric", "metric": "q33-gone", "x": 6, "y": 0, "w": 3, "h": 2}
    Metric(key="q33-gone", name="Gone", dataset="smallstack_requests", agg="count").save()
    with_card = [*board.layout, gone]
    Dashboard.objects.filter(pk=board.pk).update(layout=with_card)
    Metric.objects.filter(key="q33-gone").delete()  # the metric goes...
    Dashboard.objects.filter(pk=board.pk).update(layout=board.layout)  # ...and its card with it, committed
    stale = Dashboard.objects.get(pk=board.pk)
    stale.layout = with_card  # what the save read a moment before
    stale.name = "Renamed"
    monkeypatch.setattr(Dashboard, "_save", Dashboard._save_row)  # no refresh: the read that raced
    stale.save(update_fields=["name", "updated_at"])
    stored = Dashboard.objects.get(pk=board.pk)
    assert stored.name == "Renamed" and stored.cell("g1") is None


def test_deleting_a_metric_while_a_board_showing_it_is_deleted_is_not_a_500(board, admin):
    # Q3-2 (rest): detach_metric re-read each board by pk; one deleted partway was a 500.
    from django.db.models.signals import pre_save

    from apps.dashboards.models import Metric

    m = Metric(key="q32-metric", name="Q32", dataset="smallstack_requests", agg="count")
    m.save()
    card = {"id": "m1", "type": "metric", "metric": "q32-metric", "x": 6, "y": 0, "w": 3, "h": 2}
    first = Dashboard.objects.get(pk=board.pk)
    first.layout = [*first.layout, card]
    first.save()
    second = Dashboard(name="Second", slug="q32-second", layout=[card])
    second.save()

    def delete_the_second(sender, instance, **kwargs):
        if instance.pk == first.pk:
            Dashboard.objects.filter(pk=second.pk).delete()

    pre_save.connect(delete_the_second, sender=Dashboard, dispatch_uid="q32b")
    try:
        raw = APIToken.create_token(user=admin, name="t", access_level="staff")[1]
        rest = Client(headers={"authorization": f"Bearer {raw}"})
        resp = rest.delete(f"/smallstack/api/dashboards/metrics/{m.pk}/")
    finally:
        pre_save.disconnect(dispatch_uid="q32b", sender=Dashboard)
    assert resp.status_code in (200, 204), resp.content[:300]
    assert Dashboard.objects.get(pk=board.pk).cell("m1") is None
