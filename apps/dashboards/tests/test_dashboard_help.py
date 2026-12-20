"""Help that shows only when there is some: the dashboard's own (Settings →
Help) behind an ⓘ beside its title, and each card's behind an ⓘ beside its menu,
from the card's own ``about``, else its saved card's description, else its
metric's. The text appears on hover or focus (about-info.js)."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

from apps.dashboards.boards import board_embed, board_values, card_abouts, update_card
from apps.dashboards.models import Component, Dashboard, Metric

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_requests"
METRIC_TEXT = "Every logged request, including the API."
CARD_TEXT = "Requests split by HTTP method."


@pytest.fixture
def staff(client):
    user = User.objects.create_user("dh-staff", password="x", is_staff=True)
    client.force_login(user)
    return user


@pytest.fixture
def board(staff):
    Metric(key="dh_requests", name="Requests", dataset=DS, description=METRIC_TEXT).save()
    Metric(key="dh_quiet", name="Quiet", dataset=DS).save()
    card = Component(name="By method", key="dh_by_method", type="metric", metric="dh_quiet", description=CARD_TEXT)
    card.save()
    d = Dashboard(
        name="Ops",
        slug="dh-ops",
        layout=[
            {"id": "own", "type": "metric", "metric": "dh_quiet", "about": "Counted at the edge.", "x": 0, "y": 0},
            {"id": "metric", "type": "metric", "metric": "dh_requests", "x": 3, "y": 0},
            {"id": "saved", "component": card.key, "x": 6, "y": 0},
            {"id": "plain", "type": "metric", "metric": "dh_quiet", "x": 9, "y": 0},
        ],
    )
    d.save()
    return d


def _page(client, slug: str = "dh-ops") -> str:
    return client.get(f"/smallstack/dashboards/d/{slug}/").content.decode()


# -- the dashboard's own help --------------------------------------------------------


def test_the_dashboards_help_shows_behind_an_icon_only_when_filled_in(client, staff, board):
    html = _page(client)
    assert 'class="dash-about"' not in html  # none set: no icon
    assert "dashboards/js/about-info.js" in html
    board.about = "Numbers are this site's own traffic.\nAsk ops about gaps."
    board.save()
    html = _page(client)
    assert (
        '<button type="button" class="dash-about" data-about="Numbers are this site&#x27;s own traffic.\n'
        'Ask ops about gaps." aria-label="About this dashboard">'
    ) in html


def test_settings_offer_the_help_field(client, staff, board):
    html = client.get(reverse("dashboards/boards-update", kwargs={"pk": board.pk})).content.decode()
    assert 'name="about"' in html and ">Help <span" in html


# -- each card's help ------------------------------------------------------------------


def test_a_cards_help_is_its_own_else_its_saved_cards_else_its_metrics(staff, board):
    assert card_abouts(board.layout, staff) == {
        "own": "Counted at the edge.",
        "metric": METRIC_TEXT,
        "saved": CARD_TEXT,
    }  # "plain": no text anywhere, no icon


def test_the_page_draws_the_icon_only_on_cards_with_help(client, staff, board):
    html = _page(client)
    assert html.count('class="dash-cell-about"') == 3
    assert f'data-about="{METRIC_TEXT}" aria-label="About Requests"' not in html  # labelled by the card's name
    assert 'class="dash-cell dash-cell--metric has-about" data-cell-id="own"' in html
    assert 'class="dash-cell dash-cell--metric" data-cell-id="plain"' in html


def test_a_card_the_viewer_cant_read_shows_no_help(board):
    member = User.objects.create_user("dh-member", password="x")
    assert card_abouts(board.layout, member) == {}  # a staff-only dataset: its text could say what's in it


def test_an_embedded_dashboard_shows_the_icons_too(staff, board):
    request = RequestFactory().get("/")
    request.user = staff
    cells = {c["id"]: c for c in board_embed(board, request)["cells"]}
    assert cells["own"]["about_text"] == "Counted at the edge." and cells["plain"]["about_text"] == ""


def test_the_edit_card_dialog_saves_a_cards_help(client, staff, board):
    url = reverse("dashboards_card_edit", kwargs={"slug": "dh-ops", "cell_id": "plain"})
    assert 'name="description"' in client.get(url).content.decode()
    posted = {"type": "metric", "metric": "dh_quiet", "options": json.dumps({}), "name": "", "description": "  Why  "}
    assert client.post(url, posted).json() == {"ok": True}
    board.refresh_from_db()
    assert board.cell("plain")["about"] == "Why"
    client.post(url, {**posted, "description": ""})  # a blank one is taken off
    board.refresh_from_db()
    assert "about" not in board.cell("plain")


def test_agents_set_read_and_clear_it(staff, board):
    update_card(board, "plain", {"about": "From the edge logs."}, user=staff)
    board.refresh_from_db()
    request = RequestFactory().get("/")
    request.user = staff
    entry = next(e for e in board_values(board, request, None) if e["id"] == "plain")
    assert entry["about"] == "From the edge logs."
    update_card(board, "plain", {"about": None}, user=staff)
    board.refresh_from_db()
    assert "about" not in board.cell("plain")


def test_help_is_text_of_a_bounded_length(board):
    board.layout[0]["about"] = "x" * 1001
    with pytest.raises(ValidationError, match=r"about: text, at most 1000 characters"):
        board.save()
