"""Linked cards, the ends of a channel (main review T4-2, T2-1…T2-7).

Since 6ee0f19 a single stat, gauge or table can't send its clicks: a write
*adding* such a ``publish`` is refused. A card stored with one before the rule
(or a pie switched to one of those designs) carries a publish nobody can see or
clear in the builder. Such a publish is inert: no click sends on it, it is no
end of a channel, and a write that carries it over drops it rather than
refusing the edit. Also here: channel names are whole-string matches, a match
lands only on a column the listener can filter, a chained sender's forwarded
columns are known, and a reader isn't told the channels of cards they can't
read. The legacy cells are written straight to the database, as an upgrade
leaves them."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse

from apps.dashboards.boards import update_card
from apps.dashboards.components import channel_directory, link_gaps, link_warnings
from apps.dashboards.models import Component, Dashboard
from apps.dashboards.tests.test_dashboards import DS_STAFF
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
SRC = {"dataset": DS_STAFF, "filter_tree": {}, "agg": "count", "measure": "", "period_field": "timestamp"}
GET = {"field": "method", "op": "=", "value": "GET"}


@pytest.fixture
def staff():
    return User.objects.create_user("le-staff", password="x", is_staff=True)


@pytest.fixture
def page(staff):
    client = Client()
    client.force_login(staff)
    return client


@pytest.fixture
def rest(staff):
    return Client(headers={"authorization": f"Bearer {APIToken.create_token(user=staff, name='le')[1]}"})


@pytest.fixture
def call(rest):
    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        out = rest.post("/mcp", json.dumps(body), content_type="application/json").json()
        return out["result"]["isError"], json.loads(out["result"]["content"][0]["text"])

    return _call


def _legacy(*cells, slug="legacy"):
    """A board whose cells are stored as given, past today's checks."""
    d = Dashboard(name="Legacy", slug=slug, layout=[])
    d.save()
    Dashboard.objects.filter(pk=d.pk).update(layout=list(cells))
    return Dashboard.objects.get(pk=d.pk)


STAT = {"id": "s", "type": "metric", **SRC, "x": 0, "y": 0, "w": 3, "h": 2, "options": {"publish": "old"}}
LISTENER = {"id": "t", "type": "table", **SRC, "x": 3, "y": 0, "w": 6, "h": 4,
            "options": {"listen": {"channel": "old"}}}


def _cell(slug, cell_id):
    return Dashboard.objects.get(slug=slug).cell(cell_id)


# -- a publish its type can't send: dropped when carried, refused when added ----------


def test_a_legacy_stat_with_a_publish_can_have_its_design_changed(staff):
    d = _legacy(STAT, LISTENER)
    out = update_card(d, "s", {"filter_tree": GET}, staff)
    assert out.get("ok"), out
    stored = _cell("legacy", "s")
    assert stored["filter_tree"] == GET and "publish" not in stored["options"]


def test_rest_and_mcp_card_writes_drop_a_carried_publish(rest, call):
    _legacy(STAT, {**STAT, "id": "s2", "x": 3})
    resp = rest.patch(
        "/smallstack/dashboards/api/boards/legacy/cells/s/", json.dumps({"filter_tree": GET}), "application/json"
    )
    assert resp.status_code == 200, resp.json()
    assert "publish" not in _cell("legacy", "s")["options"]
    error, out = call("dashboard_update_card", dashboard="legacy", cell_id="s2", filter_tree=GET)
    assert not error and out.get("ok"), out
    assert "publish" not in _cell("legacy", "s2")["options"]


def test_the_edit_card_dialog_saves_a_legacy_stat(page):
    _legacy(STAT)
    url = reverse("dashboards_card_edit", kwargs={"slug": "legacy", "cell_id": "s"})
    posted = {
        "type": "metric",
        "name": "",
        "metric": "",
        **{k: v for k, v in SRC.items() if k != "filter_tree"},
        "filter_tree": json.dumps(GET),
        # What a page opened before the builder fix still posts: the hidden publish.
        "options": json.dumps({"publish": "old"}),
    }
    resp = page.post(url, posted)
    assert resp.status_code == 200, resp.content.decode()[:400]
    stored = _cell("legacy", "s")
    assert stored["filter_tree"] == GET and "publish" not in stored.get("options", {})


def test_a_whole_layout_write_keeps_an_untouched_legacy_stat_as_stored(staff):
    d = _legacy(STAT, LISTENER)
    d.layout = [{**STAT, "x": 9, "title": "Moved"}, LISTENER]  # moved and retitled: still unchanged (V1-4)
    d.save()
    assert _cell("legacy", "s")["options"] == {"publish": "old"}
    d.layout = [{**STAT, "filter_tree": GET}, LISTENER]  # its design changed: the carried publish goes
    d.save()
    assert _cell("legacy", "s")["options"] == {}


def test_a_new_publish_on_a_card_that_cant_send_is_still_refused(staff):
    d = _legacy({**STAT, "options": {}})
    with pytest.raises(ValidationError, match="nothing to send"):
        d.layout = [{**STAT, "options": {"publish": "new"}}]
        d.full_clean()
    d = _legacy(STAT, slug="legacy-2")
    out = update_card(d, "s", {"options": {"publish": "renamed"}}, staff)  # another channel is a new publish
    assert out.get("error") and "nothing to send" in " ".join(out.get("problems", [])), out


def test_a_sending_pie_switched_to_a_single_stat_drops_its_publish(staff):
    pie = {"id": "p", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3,
           "options": {"dimension": "method", "publish": "verb"}}
    d = Dashboard(name="Pie", slug="pie", layout=[pie])
    d.save()
    out = update_card(d, "p", {"type": "metric", "options": {"dimension": None}}, staff)
    assert out.get("ok"), out
    assert _cell("pie", "p")["type"] == "metric" and "publish" not in _cell("pie", "p")["options"]


def test_a_saved_card_stored_with_a_publish_can_be_edited():
    card = Component(name="Legacy stat", type="metric", **SRC)
    card.save()
    Component.objects.filter(pk=card.pk).update(options={"publish": "old"})
    card = Component.objects.get(pk=card.pk)
    card.filter_tree = GET
    card.save()
    card.refresh_from_db()
    assert card.filter_tree == GET and "publish" not in card.options
    fresh = Component(name="New stat", type="metric", **SRC, options={"publish": "new"})
    with pytest.raises(ValidationError, match="nothing to send"):
        fresh.save()


# -- an inert publish is no end of a channel (T2-6) ------------------------------------


def test_a_publish_its_card_cant_send_isnt_a_sender(page):
    d = _legacy({**STAT, "title": "Legacy stat"}, {**LISTENER, "title": "Rows"})
    assert link_gaps(d.layout) == [{"channel": "old", "names": ["Rows"], "sends": False}]
    found = channel_directory([("Legacy stat", d.layout[0], True), ("Rows", d.layout[1], True)])
    assert found == [{"channel": "old", "senders": [], "listeners": [{"name": "Rows", "here": True, "id": "t"}]}]
    html = page.get("/smallstack/dashboards/d/legacy/").content.decode()
    assert 'data-cell-id="s" data-publish' not in html and 'data-cell-id="t" data-listen="old"' in html


# -- channel names: the whole string (T2-4) --------------------------------------------


@pytest.mark.parametrize("options", [{"dimension": "method", "publish": "verb\n"}, {"listen": {"channel": "verb\n"}}])
def test_a_channel_name_with_a_trailing_newline_is_refused(options):
    cell = {"type": "pie", **SRC, "options": options}
    with pytest.raises(ValidationError, match="lower-case letters"):
        Dashboard(name="B", slug="b", layout=[cell]).full_clean()


# -- a match lands on a column the listener can filter (T2-5) -------------------------


def test_a_match_to_a_column_that_cant_be_filtered_is_refused():
    logs = {"dataset": "smallstack_log_records", "filter_tree": {}, "agg": "count", "measure": "", "period_field": "ts"}
    ok = {"type": "metric", **logs, "options": {"listen": {"channel": "verb", "map": {"method": "level"}}}}
    Dashboard(name="B", slug="b", layout=[ok]).full_clean()
    bad = {"type": "metric", **logs, "options": {"listen": {"channel": "verb", "map": {"method": "line"}}}}
    with pytest.raises(ValidationError, match="can't filter 'line'"):
        Dashboard(name="B", slug="b", layout=[bad]).full_clean()


# -- a chained sender passes on what it was sent (T2-3) -------------------------------


def test_a_card_that_listens_and_sends_names_what_it_passes_on():
    pie = {"type": "pie", **SRC, "options": {"dimension": "method", "publish": "verb"}}
    ranked = {"type": "ranked", **SRC, "options": {"dimension": "status_code", "publish": "code",
                                                   "listen": {"channel": "verb", "map": {"method": "path"}}}}
    found = {c["channel"]: c for c in channel_directory([("Pie", pie, True), ("By code", ranked, True)])}
    assert found["code"]["senders"] == [{"name": "By code", "here": True, "column": "status_code", "also": ["path"]}]
    assert found["verb"]["senders"] == [{"name": "Pie", "here": True, "column": "method"}]  # nothing passed on


# -- a reader isn't told the channels of cards they can't read (T2-7) -----------------


def test_warnings_dont_name_cards_the_reader_cant_read(staff):
    reader = User.objects.create_user("le-reader", password="x")
    d = _legacy(
        {"id": "hid", "type": "pie", **SRC, "title": "STAFFONLY", "x": 0, "y": 0, "w": 4, "h": 3,
         "options": {"dimension": "method", "publish": "secretchan"}},
        {"id": "note", "type": "text", "x": 4, "y": 0, "w": 3, "h": 2, "options": {"markdown": "hi"}},
    )
    Dashboard.objects.filter(pk=d.pk).update(shared_with_everyone=True)
    assert link_warnings(d.layout)  # the owner's view: named
    token = APIToken.create_token(user=reader, name="r", access_level="auth")[1]
    reading = Client(headers={"authorization": f"Bearer {token}"})
    values = reading.get("/smallstack/dashboards/api/boards/legacy/values/").json()
    assert "secretchan" not in json.dumps(values) and "warnings" not in values
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "dashboard_snapshot", "arguments": {"dashboard": "legacy"}}}
    snap = reading.post("/mcp", json.dumps(body), content_type="application/json").json()
    assert "secretchan" not in json.dumps(snap)
    browser = Client()
    browser.force_login(reader)
    assert "secretchan" not in browser.get("/smallstack/dashboards/d/legacy/").content.decode()


# -- the arrange list's wording (T2-8) --------------------------------------------------


def test_the_arrange_list_agrees_with_several_names_and_names_an_untitled_card_by_its_design(page):
    _legacy(
        {"id": "a", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3, "title": "Pie A",
         "options": {"dimension": "method", "publish": "x"}},
        {"id": "b", "type": "pie", **SRC, "x": 4, "y": 0, "w": 4, "h": 3, "title": "Pie B",
         "options": {"dimension": "method", "publish": "x"}},
        {"id": "cal", "type": "calendar", "x": 0, "y": 3, "w": 6, "h": 4, "options": {"publish": "day"}},
    )
    html = page.get("/smallstack/dashboards/d/legacy/").content.decode()
    assert "Pie A, Pie B send clicks to “x”" in html
    assert "Calendar (cal) sends clicks to “day”" in html
    assert link_warnings(Dashboard.objects.get(slug="legacy").layout)[0].startswith("Pie A, Pie B publish to 'x'")


# -- round 2 (gate G1) ------------------------------------------------------------------


def test_a_saved_card_stored_with_a_publish_can_be_placed(staff):
    """G1-3: placing it is a new write, and the stored (inert) publish was refused."""
    from apps.dashboards.boards import add_card

    card = Component(name="Legacy saved", type="metric", **SRC)
    card.save()
    Component.objects.filter(pk=card.pk).update(options={"publish": "lgc"})
    d = Dashboard(name="Place", slug="place", layout=[])
    d.save()
    out = add_card(d, {"component": card.key}, staff)
    assert out.get("ok"), out
    placed = Dashboard.objects.get(slug="place").layout[0]
    assert placed["component"] == card.key and "publish" not in (placed.get("options") or {})


def test_a_retitle_in_the_edit_card_dialog_keeps_an_inert_publish_as_stored(page):
    """G1-7: one rule on every surface: only a design change drops it. The dialog
    never sends the publish (it shows no field for it), so a retitle mustn't."""
    _legacy(STAT)
    url = reverse("dashboards_card_edit", kwargs={"slug": "legacy", "cell_id": "s"})
    posted = {"type": "metric", "name": "Renamed", "metric": "",
              **{k: v for k, v in SRC.items() if k != "filter_tree"}, "filter_tree": "{}", "options": "{}"}
    assert page.post(url, posted).status_code == 200
    stored = _cell("legacy", "s")
    assert stored["title"] == "Renamed" and stored["options"] == {"publish": "old"}


def test_renaming_a_saved_card_in_its_builder_keeps_an_inert_publish(page):
    card = Component(name="Legacy saved", type="metric", **SRC)
    card.save()
    Component.objects.filter(pk=card.pk).update(options={"publish": "lgc"})
    edit_url = reverse("dashboards/components-update", args=[card.pk])
    assert '<input type="hidden" name="builder" value="1">' in page.get(edit_url).content.decode()
    posted = {"name": "Renamed saved", "type": "metric", "metric": "", "visibility": "shared", "builder": "1",
              **{k: v for k, v in SRC.items() if k != "filter_tree"}, "filter_tree": "{}", "options": "{}"}
    resp = page.post(reverse("dashboards/components-update", args=[card.pk]), posted)
    assert resp.status_code == 302, resp.content.decode()[:500]
    card.refresh_from_db()
    assert card.name == "Renamed saved" and card.options == {"publish": "lgc"}


def test_an_untitled_card_has_one_name_everywhere(page, staff):
    """T2-8: the arrange list, the Add card dialog's suggestions and the Edit card
    builder each named an untitled card differently."""
    from apps.dashboards.templatetags.dashboard_tags import _channels_for

    pie = {"id": "p1", "type": "pie", **SRC, "x": 0, "y": 0, "w": 4, "h": 3,
           "options": {"dimension": "method", "publish": "one"}}
    d = Dashboard(name="Names", slug="names", layout=[pie])
    d.save()
    assert link_gaps(d.layout)[0]["names"] == ["Pie chart (p1)"]
    editor = page.get("/smallstack/dashboards/d/names/").context["editor"]
    assert editor["channels"][0]["senders"][0]["name"] == "Pie chart (p1)"
    assert _channels_for(staff, None, None, "")[0]["senders"][0]["name"] == "Pie chart (p1)"


# -- round 3 (gate G2) ------------------------------------------------------------------


@pytest.fixture
def legacy_saved():
    card = Component(name="Legacy saved", type="metric", **SRC)
    card.save()
    Component.objects.filter(pk=card.pk).update(options={"publish": "lgc"})
    return Component.objects.get(pk=card.pk)


def test_clearing_a_saved_cards_options_over_rest_and_mcp_clears_them(rest, call, legacy_saved):
    """G2-2, G4-1: one rule everywhere. ``{"publish": null}`` stored a literal
    null where a dashboard cell removes the key; ``options: null`` clears them all,
    as on a dashboard card. (``options: {}`` merges nothing, as on a card.)"""
    url = f"/smallstack/api/dashboards/components/{legacy_saved.pk}/"
    resp = rest.patch(url, json.dumps({"options": {"publish": None}}), "application/json")
    assert resp.status_code == 200, resp.content.decode()[:400]
    legacy_saved.refresh_from_db()
    assert legacy_saved.options == {}
    Component.objects.filter(pk=legacy_saved.pk).update(options={"publish": "lgc"})
    error, out = call("update_component", key=legacy_saved.key, options={"publish": None})
    assert not error, out
    legacy_saved.refresh_from_db()
    assert legacy_saved.options == {}
    Component.objects.filter(pk=legacy_saved.pk).update(options={"publish": "lgc"})
    assert rest.patch(url, json.dumps({"options": None}), "application/json").status_code == 200
    legacy_saved.refresh_from_db()
    assert legacy_saved.options == {}


def test_a_saved_cards_options_merge_key_by_key_as_a_dashboard_cards_do(rest, call, staff):
    """G4-1: a saved card's options were replaced whole over REST PATCH and MCP
    update_component, while a dashboard card's merge: {dimension, listen: null}
    silently dropped its limit. Now both merge; a key left out stays, null removes
    one. PUT is still the whole object."""
    opts = {"dimension": "method", "limit": 7, "listen": {"channel": "verb"}}
    card = Component(name="Ranked", type="ranked", **SRC, options=opts)
    card.save()
    url = f"/smallstack/api/dashboards/components/{card.pk}/"
    resp = rest.patch(url, json.dumps({"options": {"dimension": "path", "listen": None}}), "application/json")
    assert resp.status_code == 200, resp.content.decode()[:400]
    card.refresh_from_db()
    assert card.options == {"dimension": "path", "limit": 7}
    error, out = call("update_component", key=card.key, options={"limit": 3})
    assert not error, out
    card.refresh_from_db()
    assert card.options == {"dimension": "path", "limit": 3}
    # PUT sends the whole card: its options are what it sends.
    whole = {"name": "Ranked", "type": "ranked", **SRC, "filter_tree": {}, "options": {"dimension": "method"}}
    resp = rest.put(url, json.dumps(whole), "application/json")
    assert resp.status_code == 200, resp.content.decode()[:400]
    card.refresh_from_db()
    assert card.options == {"dimension": "method"}
    # The same write on a dashboard card, for comparison: the one rule.
    d = Dashboard(name="Cmp", slug="cmp", layout=[{"id": "r", "type": "ranked", **SRC, "options": opts}])
    d.save()
    assert update_card(d, "r", {"options": {"dimension": "path", "listen": None}}, staff).get("ok")
    assert _cell("cmp", "r")["options"] == {"dimension": "path", "limit": 7}


def test_a_null_option_in_a_layout_write_removes_the_key(staff):
    d = _legacy(STAT)
    d.layout = [{**STAT, "options": {"publish": None}}]
    d.save()
    assert _cell("legacy", "s")["options"] == {}


def test_placing_a_saved_card_you_cant_read_is_refused_in_a_plain_sentence():
    """G2-4: "card the new card would draw data you can't open: pick a dataset…"."""
    from apps.dashboards.boards import add_card

    reader = User.objects.create_user("le-reader2", password="x")
    secret = Component(name="Staff stat", type="metric", **SRC)
    secret.save()
    d = Dashboard(name="Mine", slug="mine", layout=[], owner=reader)
    d.save()
    out = add_card(d, {"component": secret.key}, reader)
    assert out["error"].startswith(f"the saved card {secret.key!r} draws data you can't open"), out
    assert "card the new card" not in out["error"] and "pick a dataset" not in out["error"]
    out = add_card(d, {"type": "metric", **SRC}, reader)
    assert out["error"].startswith("the new card would draw data you can't open"), out


# -- round 5 (gate G5) ------------------------------------------------------------------


def test_options_sent_as_a_json_string_merge_too_and_a_non_object_is_refused(rest, call, staff):
    """G5-4: options as a JSON *string* (a form-encoded body, a client that
    stringifies) replaced the saved card's options instead of merging."""
    opts = {"dimension": "method", "limit": 7}
    card = Component(name="Ranked", type="ranked", **SRC, options=opts)
    card.save()
    url = f"/smallstack/api/dashboards/components/{card.pk}/"
    resp = rest.patch(url, json.dumps({"options": json.dumps({"dimension": "path"})}), "application/json")
    assert resp.status_code == 200, resp.content.decode()[:400]
    card.refresh_from_db()
    assert card.options == {"dimension": "path", "limit": 7}
    error, out = call("update_component", key=card.key, options=json.dumps({"limit": 3}))
    assert not error, out
    card.refresh_from_db()
    assert card.options == {"dimension": "path", "limit": 3}
    for bad in ("[1, 2]", "not json", "3"):
        resp = rest.patch(url, json.dumps({"options": bad}), "application/json")
        assert resp.status_code == 400 and "options" in resp.json()["errors"], (bad, resp.content)
        assert "JSON object" in json.dumps(resp.json()), resp.json()
    card.refresh_from_db()
    assert card.options == {"dimension": "path", "limit": 3}
    # A dashboard card's options, the same rule.
    d = Dashboard(name="Cmp", slug="cmp", layout=[{"id": "r", "type": "ranked", **SRC, "options": opts}])
    d.save()
    assert update_card(d, "r", {"options": json.dumps({"dimension": "path"})}, staff).get("ok")
    assert _cell("cmp", "r")["options"] == {"dimension": "path", "limit": 7}
    out = update_card(d, "r", {"options": "[1]"}, staff)
    assert "JSON object" in out.get("error", ""), out


# -- round 6 (gate G7) ------------------------------------------------------------------


@pytest.mark.parametrize(
    "sent",
    ["", "[]", [], json.dumps(json.dumps({"style": {"format": "percent"}}))],
    ids=["empty-text", "empty-list-text", "empty-list", "double-encoded"],
)
def test_a_saved_cards_options_that_arent_an_object_are_refused_and_nothing_is_written(rest, call, sent):
    """G7-2: '', '[]' and [] wiped every option, and a double-encoded object
    replaced them whole. Anything that isn't a JSON object after one decode is
    refused; only options: null clears."""
    opts = {"listen": {"channel": "g7"}, "style": {"format": "number"}}
    card = Component(name="Stat", type="metric", **SRC, options=opts)
    card.save()
    url = f"/smallstack/api/dashboards/components/{card.pk}/"
    resp = rest.patch(url, json.dumps({"options": sent}), "application/json")
    assert resp.status_code == 400 and "JSON object" in json.dumps(resp.json()), resp.content.decode()[:300]
    error, out = call("update_component", key=card.key, options=sent)
    assert error and "JSON object" in json.dumps(out), out
    card.refresh_from_db()
    assert card.options == opts


@pytest.mark.parametrize("bad", ['{"dimension": "method"}', ["a"], 5, "x"])
def test_a_layout_write_with_a_card_whose_options_arent_an_object_is_refused_not_a_500(rest, call, bad):
    """G7-3: a dataset card's non-object options crashed the layout check
    (AttributeError: 500 over REST, an internal error over MCP)."""
    d = Dashboard(name="Lay", slug="lay", layout=[])
    d.save()
    cell = {"id": "s", "type": "ranked", **SRC, "options": bad}
    resp = rest.patch(f"/smallstack/api/dashboards/boards/{d.pk}/", json.dumps({"layout": [cell]}), "application/json")
    assert resp.status_code == 400, resp.content.decode()[:300]
    assert "layout[0].options: expected an object" in json.dumps(resp.json())
    error, out = call("create_dashboard", name="Lay two", slug="lay-two", layout=[cell])
    assert error and "layout[0].options: expected an object" in json.dumps(out), out
    assert Dashboard.objects.get(slug="lay").layout == [] and not Dashboard.objects.filter(slug="lay-two").exists()


# -- round 8 (gate G11) -----------------------------------------------------------------


def _defaults(kind):
    from apps.dashboards.components import get_component_type

    return {s["name"]: s["default"] for s in get_component_type(kind).options_schema if "default" in s}


@pytest.mark.parametrize("kind", ["metric", "gauge", "table"])
def test_a_retitle_in_the_dialog_keeps_an_inert_publish_even_when_the_builder_fills_defaults(page, kind):
    """G11-1: the builder posts the type's default options (a table's rows 10,
    totals false) for keys the stored card lacks, so a pure retitle of a legacy
    table counted as a design change and dropped its publish."""
    stored_options = {"publish": "old", "listen": {"channel": "lgx"}}
    _legacy({**STAT, "type": kind, "options": stored_options, "w": 4, "h": 3})
    url = reverse("dashboards_card_edit", kwargs={"slug": "legacy", "cell_id": "s"})
    posted_options = {"listen": {"channel": "lgx"}, **_defaults(kind)}  # what the builder posts
    posted = {"type": kind, "name": "Renamed", "metric": "", "builder": "1",
              **{k: v for k, v in SRC.items() if k != "filter_tree"}, "filter_tree": "{}",
              "options": json.dumps(posted_options)}
    resp = page.post(url, posted)
    assert resp.status_code == 200, resp.content.decode()[:400]
    stored = _cell("legacy", "s")
    assert stored["title"] == "Renamed" and stored["options"] == stored_options  # byte for byte


@pytest.mark.parametrize("kind", ["metric", "gauge", "table"])
def test_renaming_a_saved_card_in_its_builder_keeps_an_inert_publish_with_defaults_posted(page, kind):
    stored_options = {"publish": "lgc", "listen": {"channel": "lgx"}}
    card = Component(name="Legacy saved", type=kind, **SRC)
    card.save()
    Component.objects.filter(pk=card.pk).update(options=stored_options)
    posted = {"name": "Renamed saved", "type": kind, "metric": "", "visibility": "shared", "builder": "1",
              **{k: v for k, v in SRC.items() if k != "filter_tree"}, "filter_tree": "{}",
              "options": json.dumps({"listen": {"channel": "lgx"}, **_defaults(kind)})}
    resp = page.post(reverse("dashboards/components-update", args=[card.pk]), posted)
    assert resp.status_code == 302, resp.content.decode()[:500]
    card.refresh_from_db()
    assert card.name == "Renamed saved" and card.options == stored_options
