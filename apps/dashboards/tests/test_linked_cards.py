"""Linked cards: a click on one card narrows another. The bus is in the page
(cards.js); the server's part is that a listening card redraws narrowed to the
slice it's sent, mapped to its columns, checked against its data, and only
ever narrowed — never widened, never pointed at a column it doesn't have."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from apps.dashboards.models import Dashboard
from apps.dashboards.tests.test_dashboards import DS_STAFF, _seed

pytestmark = pytest.mark.django_db

SRC = {"dataset": DS_STAFF, "filter_tree": {}, "agg": "count", "measure": "", "period_field": "timestamp"}
GET = json.dumps({"field": "method", "op": "=", "value": "GET"})


@pytest.fixture
def staff(client):
    user = get_user_model().objects.create_user("lk-staff", password="x", is_staff=True)
    client.force_login(user)
    return user


def _board(*cells):
    d = Dashboard(name="Linked", slug="linked", layout=list(cells))
    d.save()
    return d


def _cell(client, cell_id, narrow=""):
    url = f"/smallstack/dashboards/d/linked/cells/{cell_id}/"
    return client.get(url + (f"?narrow={quote(narrow)}" if narrow else "")).content.decode()


def test_a_listening_card_redraws_narrowed_to_what_it_was_sent(client, staff):
    _seed()  # GET ×3, POST, DELETE
    _board(
        {"id": "by", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3,
         "options": {"dimension": "method", "publish": "verb"}},
        {"id": "n", "type": "metric", **SRC, "x": 4, "y": 0, "w": 3, "h": 2,
         "options": {"listen": {"channel": "verb"}}},
        {"id": "t", "type": "table", **SRC, "x": 0, "y": 3, "w": 6, "h": 4,
         "options": {"rows": 10, "listen": {"channel": "verb"}, "drilldown": {"columns": ["method", "path"]}}},
    )
    assert ">5<" in _cell(client, "n")
    narrowed = _cell(client, "n", GET)
    assert ">3<" in narrowed
    # Its rows open narrowed too: the slice rides on every rows link it draws.
    assert "rows/?narrow=" in narrowed and "%22GET%22" in narrowed
    table = _cell(client, "t", GET)
    assert "3 rows" in table and ">POST<" not in table
    # The page marks who sends and who listens, for cards.js.
    page = client.get("/smallstack/dashboards/d/linked/").content.decode()
    assert 'data-cell-id="by" data-publish="verb"' in page and 'data-cell-id="n" data-listen="verb"' in page


def test_a_slice_only_narrows_and_is_refused_rather_than_dropped(client, staff):
    _seed()
    _board(
        {"id": "n", "type": "metric", **{**SRC, "filter_tree": {"field": "method", "op": "=", "value": "POST"}},
         "options": {"listen": {"channel": "verb"}}},
        {"id": "plain", "type": "metric", **SRC, "x": 3, "options": {}},
    )
    assert ">0<" in _cell(client, "n", GET)  # POST AND GET: nothing — the card's own filter still holds
    bad = json.dumps({"field": "nope", "op": "=", "value": "x"})
    assert "filters a column this card" in _cell(client, "n", bad)  # never the whole set under a narrowed heading
    assert "listen to other cards" in _cell(client, "plain", GET)
    assert "sent to this card isn" in _cell(client, "n", "{not json")


def test_a_map_points_their_column_at_mine(client, staff):
    _seed()
    _board({"id": "n", "type": "metric", **SRC, "options": {"listen": {"channel": "s", "map": {"verb": "method"}}}})
    assert ">3<" in _cell(client, "n", json.dumps({"field": "verb", "op": "=", "value": "GET"}))


def test_a_listener_that_publishes_sends_its_slice_on(client, staff):
    """Chaining: the second card's clicks carry the first card's slice too."""
    _seed()
    options = {"dimension": "status_code", "publish": "b", "listen": {"channel": "a"}}
    _board({"id": "by", "type": "ranked", **SRC, "options": options})
    html = _cell(client, "by", GET)
    links = [part.split('"')[0] for part in html.split("rows/?narrow=")[1:]]
    assert links and all("%22GET%22" in link and "status_code" in link for link in links)  # the slice AND its own group


@pytest.mark.parametrize(
    "cell, reason",
    [
        ({"type": "text", "options": {"markdown": "x", "publish": "a"}}, "draws no data"),
        ({"type": "metric", **SRC, "options": {"publish": "Has Spaces"}}, "channel name"),
        ({"type": "table", **SRC, "options": {"listen": {"channel": "a"}, "publish": "a"}}, "listen.channel"),
        ({"type": "metric", **SRC, "options": {"listen": {"channel": "a", "map": {"x": "ghost"}}}}, "column 'ghost'"),
        ({"type": "metric", **SRC, "options": {"listen": "a"}}, "listen:"),
    ],
)
def test_links_are_checked_on_save(cell, reason):
    with pytest.raises(ValidationError, match=reason):
        Dashboard(name="B", slug="b", layout=[cell]).full_clean()


# -- a calendar's days -----------------------------------------------------------------

DAY = json.dumps(
    {"and": [{"field": "date", "op": ">=", "value": "2026-01-02"}, {"field": "date", "op": "<", "value": "2026-01-03"}]}
)


def _calendar_key(user):
    from apps.calendar.dashboard_cards import calendar_choices

    return calendar_choices(user)[0][0]


def test_a_calendar_card_sends_its_days_and_can_be_checked(client, staff):
    key = _calendar_key(staff)
    _board(
        {"id": "cal", "type": "calendar", "x": 0, "y": 0, "w": 4, "h": 4,
         "options": {"calendars": key, "mode": "month", "publish": "day"}},
        {"id": "t", "type": "table", **SRC, "x": 4, "y": 0, "w": 8, "h": 4, "options": {"listen": {"channel": "day"}}},
    )
    cell = _cell(client, "cal")
    assert 'data-day="' in cell and "data-day-label=" in cell  # each day carries what a click sends
    page = client.get("/smallstack/dashboards/d/linked/").content.decode()
    assert 'data-cell-id="cal" data-publish="day"' in page
    with pytest.raises(ValidationError, match="nothing to narrow"):
        Dashboard(name="B", slug="b", layout=[
            {"type": "calendar", "options": {"calendars": key, "listen": {"channel": "x"}}}
        ]).full_clean()


def test_a_day_lands_on_the_listeners_own_date_column(client, staff):
    """A calendar sends a day on "date"; a listener reads it on its period
    column, or on the column its map names, or says why it can't."""
    from datetime import datetime

    from django.utils import timezone

    from apps.activity.models import RequestLog

    _seed()
    on_the_day = timezone.make_aware(datetime(2026, 1, 2, 12, 0))
    first = RequestLog.objects.order_by("pk").first()
    RequestLog.objects.filter(pk=first.pk).update(timestamp=on_the_day)
    no_period = {**SRC, "period_field": ""}
    _board(
        {"id": "n", "type": "metric", **SRC, "options": {"listen": {"channel": "day"}}},
        {"id": "m", "type": "metric", **no_period, "x": 3,
         "options": {"listen": {"channel": "day", "map": {"date": "timestamp"}}}},
        {"id": "none", "type": "metric", **no_period, "x": 6, "options": {"listen": {"channel": "day"}}},
    )
    assert ">1<" in _cell(client, "n", DAY)  # its period column, by default
    assert ">1<" in _cell(client, "m", DAY)  # the column its map names
    assert "no period column" in _cell(client, "none", DAY)


# -- who can send, and what the builder knows about channels -------------------------


@pytest.mark.parametrize("kind", ["metric", "gauge", "table"])
def test_a_card_whose_click_opens_all_its_rows_cant_send(kind):
    """One number and a table have no slice to send: their click opens every row."""
    with pytest.raises(ValidationError, match="nothing to send"):
        Dashboard(name="B", slug="b", layout=[{"type": kind, **SRC, "options": {"publish": "a"}}]).full_clean()


def test_the_builder_offers_send_clicks_to_only_on_cards_that_pick_a_slice():
    from apps.dashboards.components import components_payload

    sends = {t["type"] for t in components_payload(None)["types"] if t["publishes"]}
    assert {"metric_group", "bars", "pie", "ranked", "trend", "calendar"} <= sends
    assert not sends & {"metric", "gauge", "table", "text", "menu"}


def test_the_channel_directory_says_what_each_sender_sends():
    from apps.dashboards.components import channel_directory

    pie = {"type": "pie", **SRC, "options": {"dimension": "method", "publish": "verb"}}
    trend = {"type": "trend", **SRC, "options": {"publish": "when"}}
    cal = {"type": "calendar", "options": {"calendars": "x", "publish": "day"}}
    table = {"type": "table", **SRC, "options": {"listen": {"channel": "verb"}}}
    found = channel_directory(
        [("Elsewhere pie", pie, False), ("By method", pie, True), ("By method", pie, False),
         ("Requests over time", trend, True), ("Calendar", cal, True), ("Rows", table, True)]
    )
    by = {c["channel"]: c for c in found}
    assert by["verb"]["senders"] == [  # this dashboard's first; a card named twice, once
        {"name": "By method", "here": True, "column": "method"},
        {"name": "Elsewhere pie", "here": False, "column": "method"},
    ]
    assert by["verb"]["listeners"] == [{"name": "Rows", "here": True}]
    assert by["when"]["senders"][0]["column"] == "timestamp"  # a trend's buckets: its period column
    assert by["day"]["senders"][0]["column"] == "date"  # a calendar sends days


def test_the_edit_card_dialog_knows_this_dashboards_channels(client, staff):
    _board(
        {"id": "by", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "By method",
         "options": {"dimension": "method", "publish": "verb"}},
        {"id": "n", "type": "metric", **SRC, "x": 4, "y": 0, "w": 3, "h": 2,
         "options": {"listen": {"channel": "verb"}}},
    )
    html = client.get("/smallstack/dashboards/d/linked/cards/n/edit/").content.decode()
    data = json.loads(html.split('id="cb-data" type="application/json">')[1].split("</script>")[0])
    assert data["on_dashboard"] is True
    verb = next(c for c in data["channels"] if c["channel"] == "verb")
    assert verb["senders"] == [{"name": "By method", "here": True, "column": "method", "id": "by"}]
    assert verb["listeners"] == []  # the card being edited isn't listed as its own listener


def test_the_builder_doesnt_list_a_sender_over_data_the_reader_cant_read(client):
    reader = get_user_model().objects.create_user("lk-reader", password="x")
    client.force_login(reader)
    d = _board({"id": "by", "type": "pie", **SRC, "options": {"dimension": "method", "publish": "verb"}})
    Dashboard.objects.filter(pk=d.pk).update(shared_with_everyone=True)
    from apps.dashboards.templatetags.dashboard_tags import _channels_for

    assert _channels_for(reader, None, None, "") == []  # DS_STAFF: its column would name staff data


def test_arranging_names_a_channel_with_nothing_at_the_other_end(client, staff):
    _board(
        {"id": "by", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "By method",
         "options": {"dimension": "method", "publish": "verb"}},
        {"id": "n", "type": "metric", **SRC, "x": 4, "y": 0, "w": 3, "h": 2, "title": "Total",
         "options": {"listen": {"channel": "verbs"}}},
    )
    page = client.get("/smallstack/dashboards/d/linked/").content.decode()
    assert "By method sends clicks to “verb”, but no card here listens to it." in page
    assert "Total listens to “verbs”, but no card here sends clicks to it." in page


def test_a_gap_between_cards_the_reader_cant_see_isnt_named():
    from apps.dashboards.components import link_gaps

    layout = [
        {"id": "a", "type": "pie", "title": "Hidden", "options": {"publish": "x"}},
        {"id": "b", "type": "metric", "title": "Seen", "options": {"listen": {"channel": "y"}}},
        {"id": "c", "type": "pie", "title": "Hidden too", "options": {"publish": "y"}},
    ]
    assert link_gaps(layout, shown={"b"}) == []  # x's only end is hidden; y has both ends
    assert [g["names"] for g in link_gaps(layout)] == [["Hidden"]]


# -- picking cards, not names: idle senders, the Links panel, links for agents ----------------------


def test_a_channel_name_starts_from_the_column_a_click_filters():
    from apps.dashboards.components import channel_name

    assert channel_name("method") == "method"
    assert channel_name("Status Code") == "status-code"
    assert channel_name("__x__") == "x"
    assert channel_name("") == "" and channel_name("!!!") == ""


def test_idle_senders_are_the_cards_here_that_could_send_but_dont():
    from apps.dashboards.components import idle_senders

    layout = [
        {"id": "by", "type": "pie", **SRC, "options": {"dimension": "method", "publish": "method"}},
        {"id": "st", "type": "bars", **SRC, "title": "Statuses", "options": {"dimension": "status_code"}},
        {"id": "again", "type": "pie", **SRC, "title": "Methods again", "options": {"dimension": "method"}},
        {"id": "n", "type": "metric", **SRC, "options": {}},  # a single stat has nothing to send
        {"id": "saved", "component": "some-card"},  # its options are the saved card's
        {"id": "me", "type": "trend", **SRC, "options": {}},
    ]
    found = idle_senders(layout, skip="me")
    assert [(c["id"], c["column"], c["channel"]) for c in found] == [
        ("st", "status_code", "status_code"),
        ("again", "method", "method-2"),  # "method" is taken: a new name, not a second sender on it
    ]
    assert found[0]["name"] == "Statuses"
    assert idle_senders(layout, shown={"by", "n"}) == []  # only cards the reader may read


def test_the_edit_card_dialog_offers_the_cards_that_could_send(client, staff):
    _board(
        {"id": "st", "type": "bars", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "Statuses",
         "options": {"dimension": "status_code"}},
        {"id": "n", "type": "metric", **SRC, "x": 4, "y": 0, "w": 3, "h": 2, "options": {}},
        {"id": "t", "type": "trend", **SRC, "x": 7, "y": 0, "w": 3, "h": 2, "options": {}},
    )
    html = client.get("/smallstack/dashboards/d/linked/cards/t/edit/").content.decode()
    data = json.loads(html.split('id="cb-data" type="application/json">')[1].split("</script>")[0])
    assert [c["id"] for c in data["idle_senders"]] == ["st"]  # not the trend being edited
    page = client.get("/smallstack/dashboards/d/linked/").content.decode()
    editor = json.loads(page.split('id="dash-editor-data" type="application/json">')[1].split("</script>")[0])
    assert {c["id"] for c in editor["idle_senders"]} == {"st", "t"}


def test_picking_a_card_that_could_send_switches_it_on_through_the_page(client, staff):
    """The dialogs switch a sender on with the page's session: PATCH …/cells/<id>/ with
    the CSRF token, merging options.publish into the card and nothing else."""
    from django.test import Client

    browser = Client(enforce_csrf_checks=True)
    browser.force_login(staff)
    _board({"id": "st", "type": "bars", **SRC, "title": "Statuses", "options": {"dimension": "status_code"}})
    page = browser.get("/smallstack/dashboards/d/linked/")
    url = page.content.decode().split('data-card-api-url="')[1].split('"')[0].replace("CELL", "st")
    resp = browser.patch(
        url,
        json.dumps({"options": {"publish": "status_code"}}),
        content_type="application/json",
        headers={"x-csrftoken": page.cookies["csrftoken"].value},
    )
    assert resp.status_code == 200, resp.content
    cell = Dashboard.objects.get(slug="linked").cell("st")
    assert cell["options"] == {"dimension": "status_code", "publish": "status_code"}


def _links_board():
    return _board(
        {"id": "by", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "By method",
         "options": {"dimension": "method", "publish": "method"}},
        {"id": "n", "type": "metric", **SRC, "x": 4, "y": 0, "w": 3, "h": 2, "title": "Total",
         "options": {"listen": {"channel": "method", "map": {"method": "method"}}}},
        {"id": "st", "type": "bars", **SRC, "x": 7, "y": 0, "w": 4, "h": 3, "title": "Statuses",
         "options": {"dimension": "status_code", "listen": {"channel": "method"}, "publish": "status"}},
        {"id": "rows", "type": "table", **SRC, "x": 0, "y": 3, "w": 8, "h": 4, "title": "Rows",
         "options": {"listen": {"channel": "status"}}},
    )


def test_an_agent_reads_back_who_is_linked_to_whom(staff):
    from apps.dashboards.boards import board_links
    from apps.dashboards.tests.test_dashboards import _call

    _links_board()
    snap = _call("dashboard_snapshot", {"dashboard": "linked"}, staff)
    by = {link["channel"]: link for link in snap["links"]}
    assert by["method"]["senders"] == [{"name": "By method", "column": "method", "id": "by"}]
    assert by["method"]["listeners"] == [
        {"name": "Statuses", "id": "st"},
        {"name": "Total", "id": "n", "map": {"method": "method"}},
    ]
    assert by["status"]["senders"] == [{"name": "Statuses", "column": "status_code", "id": "st", "also": ["method"]}]
    assert by["status"]["listeners"] == [{"name": "Rows", "id": "rows"}]
    assert "warnings" not in snap
    # Nothing linked: no links key at all.
    assert board_links(Dashboard(name="E", slug="e", layout=[]), staff) == {}


def test_the_rest_read_carries_the_links_and_hides_unreadable_cards(client, staff):
    _links_board()
    got = client.get("/smallstack/dashboards/api/boards/linked/values/").json()
    assert {link["channel"] for link in got["links"]} == {"method", "status"}
    reader = get_user_model().objects.create_user("lk-reader2", password="x")
    Dashboard.objects.filter(slug="linked").update(shared_with_everyone=True)
    client.force_login(reader)
    got = client.get("/smallstack/dashboards/api/boards/linked/values/").json()
    assert "links" not in got  # DS_STAFF cards: a reader isn't told what they send


def test_arranging_shows_each_cards_links_and_the_links_panel(client, staff):
    _links_board()
    page = client.get("/smallstack/dashboards/d/linked/").content.decode()
    assert 'class="dash-links-panel"' in page and "Linked cards (2)" in page
    assert 'data-link-channel="method" title="Clicks here are sent on “method”"' in page
    assert 'data-link-channel="status" title="Narrowed by clicks on “status”"' in page
    assert "Total (method as method)" in page
