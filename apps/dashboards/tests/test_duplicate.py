"""Duplicate: the create form opened with an existing metric's or card's
settings (``?from=<key>``), nothing saved until Save. The copy starts
personal, named "(copy)", and gets its own key from its name."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.dashboards.models import Component, Metric
from apps.dashboards.tests.support import own, own_post

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_requests"
TREE = {"field": "status_code", "op": ">=", "value": 500}


@pytest.fixture
def staff(client):
    user = User.objects.create_user(username="dup", password="pw-123456", is_staff=True)
    client.force_login(user)
    return user


def test_a_metric_duplicates_into_a_prefilled_form_and_saves_as_its_own_row(client, staff):
    original = Metric(
        key="server_errors",
        name="Server errors",
        description="5xx",
        dataset=DS,
        filter_tree=TREE,
        period_field="timestamp",
        format="compact",
        thresholds=[{"op": ">=", "value": 10, "state": "danger"}],
        tags="ops",
    )
    original.save()
    page = client.get(original.get_absolute_url()).content.decode()
    confirm = reverse("dashboards_duplicate", args=["metric", original.pk])
    assert f'hx-get="{confirm}"' in page and ">Duplicate<" in page
    # The confirmation says what the copy will be, then opens the form.
    note = client.get(confirm, HTTP_HX_REQUEST="true").content.decode()
    assert f'href="{reverse("dashboards/metrics-create")}?from=server_errors"' in note
    assert "Server errors (copy)" in note and "starts personal" in note and "<html" not in note
    resp = client.get(reverse("dashboards/metrics-create"), {"from": "server_errors"})
    assert resp.status_code == 200
    initial = resp.context["form"].initial
    assert initial["name"] == "Server errors (copy)" and "key" not in initial
    assert initial["filter_tree"] == TREE and initial["thresholds"] == original.thresholds
    assert initial["period_field"] == "timestamp" and initial["format"] == "compact" and initial["tags"] == "ops"
    assert initial["visibility"] == "personal"
    # Saved: a second row, its own key, personal to the person, the original untouched.
    resp = client.post(
        reverse("dashboards/metrics-create"),
        {
            "name": "Server errors, weekly",
            "source": "dataset",
            "dataset": DS,
            "filter_tree": '{"field": "status_code", "op": ">=", "value": 500}',
            "agg": "count",
            "period_field": "timestamp",
            "format": "compact",
            "thresholds": "[]",
            "tags": "ops",
            "visibility": "personal",
        },
    )
    assert resp.status_code == 302, getattr(resp, "context", None) and resp.context["form"].errors
    copy = Metric.objects.get(key="server_errors_weekly")
    assert copy.owner == staff and copy.filter_tree == TREE
    original.refresh_from_db()
    assert original.name == "Server errors" and original.owner is None and Metric.objects.count() == 2
    # An unknown or unviewable original: the plain form.
    plain = client.get(reverse("dashboards/metrics-create"), {"from": "nope"})
    assert "filter_tree" not in plain.context["form"].initial


def test_a_card_duplicates_from_its_builder(client, staff):
    Metric(key="m", name="M", dataset=DS).save()
    card = Component(
        name="M by method",
        key="m_by_method",
        type="metric_group",
        **own("m"),
        options={"dimension": "method"},
        tags="ops",
    )
    card.save()
    page = client.get(reverse("dashboards/components-update", args=[card.pk])).content.decode()
    confirm = reverse("dashboards_duplicate", args=["component", card.pk])
    assert f'hx-get="{confirm}"' in page and ">Duplicate<" in page
    note = client.get(confirm).content.decode()  # without htmx: a page of its own
    assert f'href="{reverse("dashboards/components-create")}?from=m_by_method"' in note and "<html" in note
    resp = client.get(reverse("dashboards/components-create"), {"from": "m_by_method"})
    initial = resp.context["form"].initial
    assert initial["name"] == "M by method (copy)" and initial["type"] == "metric_group"
    assert initial["dataset"] == DS and initial["metric"] == ""  # its own source comes along
    assert initial["options"] == {"dimension": "method"} and initial["tags"] == "ops"
    assert initial["visibility"] == "personal"
    resp = client.post(
        reverse("dashboards/components-create"),
        {"name": "M by path", "type": "metric_group", **own_post("m"), "options": '{"dimension": "path"}', "tags": "x"},
    )
    assert resp.status_code == 302
    copy = Component.objects.get(key="m_by_path")
    assert copy.options["dimension"] == "path" and Component.objects.count() == 2


def test_someone_who_cannot_see_the_original_gets_the_plain_form(client):
    owner = User.objects.create_user(username="owner", password="pw-123456")
    Metric(key="private", name="Private", dataset=DS, owner=owner).save()
    client.force_login(User.objects.create_user(username="other", password="pw-123456"))
    resp = client.get(reverse("dashboards/metrics-create"), {"from": "private"})
    if resp.status_code == 200:
        assert "dataset" not in resp.context["form"].initial


@pytest.mark.parametrize(
    "model, url_base, page_name, carried",
    [
        (
            "Dashboard",
            "boards",
            "dashboards_dashboard",
            {"layout": [{"type": "metric", "metric": "m"}], "refresh_seconds": 60},
        ),
        ("Report", "reports", "dashboards_report", {"items": [{"metric": "m"}], "periods": ["mtd", "pmtd"]}),
        ("Playlist", "playlists", "dashboards_playlist", {"items": [], "seconds": 20, "loop": False}),
        (
            "GoalList",
            "goals",
            "dashboards_goals",
            {"sections": [{"title": "S", "goals": [{"metric": "m", "target": {"op": ">=", "value": 1}}]}]},
        ),
    ],
)
def test_the_slug_keyed_types_duplicate_the_same_way(client, staff, model, url_base, page_name, carried):
    from apps.dashboards import models as m

    Metric(key="m", name="M", dataset=DS).save()
    cls = getattr(m, model)
    original = cls(name="Original", slug="original", tags="ops", **carried)
    original.save()
    create = reverse(f"dashboards/{url_base}-create")
    page = client.get(reverse(page_name, args=["original"])).content.decode()
    kind = {"Dashboard": "dashboard", "Report": "report", "Playlist": "playlist", "GoalList": "goals"}[model]
    confirm = reverse("dashboards_duplicate", args=[kind, original.pk])
    # A dashboard keeps it in its header's ⋯ menu, as "Duplicate…" (a dialog follows).
    assert f'hx-get="{confirm}"' in page and (">Duplicate<" in page or ">Duplicate…<" in page)
    assert f'href="{create}?from=original"' in client.get(confirm, HTTP_HX_REQUEST="true").content.decode()
    initial = client.get(create, {"from": "original"}).context["form"].initial
    assert initial["name"] == "Original (copy)" and initial["slug"] == "original-copy" and initial["tags"] == "ops"
    # Compared with the saved row: a goal list's sections are normalised on save (ids added).
    assert initial["visibility"] == "personal" and all(initial[k] == getattr(original, k) for k in carried)
    # A second duplicate gets the next free slug.
    cls(name="Original (copy)", slug="original-copy", **carried).save()
    assert client.get(create, {"from": "original"}).context["form"].initial["slug"] == "original-copy-2"
    assert "slug" not in client.get(create, {"from": "nope"}).context["form"].initial


def _posted_by_the_page(html: str, form_id: str) -> dict[str, str]:
    """What a browser submits from the form *form_id* as rendered: every named
    input (radios and checkboxes only when checked), textarea and selected
    option, so a field the page doesn't render isn't sent either."""
    from html.parser import HTMLParser

    class Form(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.inside, self.data, self.textarea, self.select = False, {}, None, None

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form":
                self.inside = a.get("id") == form_id
            if not self.inside or not a.get("name") and tag != "option":
                return
            if tag == "input" and a.get("type") not in ("submit", "button", "file"):
                if a.get("type") in ("radio", "checkbox") and "checked" not in a:
                    return
                self.data[a["name"]] = a.get("value") or ""
            elif tag == "textarea":
                self.textarea = a["name"]
                self.data[a["name"]] = ""
            elif tag == "select":
                self.select = a["name"]
            elif tag == "option" and self.select and "selected" in a:
                self.data[self.select] = a.get("value") or ""

        def handle_endtag(self, tag):
            if tag == "form":
                self.inside = False
            elif tag == "textarea":
                self.textarea = None
            elif tag == "select":
                self.select = None

        def handle_data(self, data):
            if self.textarea:
                self.data[self.textarea] += data

    parser = Form()
    parser.feed(html)
    return parser.data


def test_a_duplicated_dashboard_is_saved_with_its_cards(client, staff):
    """T2-2: the create page rendered no layout field, and the form drops a layout
    it isn't sent, so Save made a copy with no cards. Asserted on the saved row."""
    from apps.dashboards.models import Dashboard

    Metric(key="m", name="M", dataset=DS).save()
    layout = [
        {"id": "a", "type": "metric", "metric": "m", "x": 0, "y": 0, "w": 3, "h": 2},
        {"id": "b", "type": "text", "x": 3, "y": 0, "w": 4, "h": 2, "options": {"markdown": "hello"}},
    ]
    Dashboard(name="Original", slug="original", layout=layout).save()
    create = reverse("dashboards/boards-create")
    html = client.get(create, {"from": "original"}).content.decode()
    assert html.count('class="df-mini-cell') == 2  # the preview shows what the copy will have
    posted = _posted_by_the_page(html, "df-form")
    resp = client.post(f"{create}?from=original", posted)
    assert resp.status_code == 302, resp.content.decode()[:600]
    copy = Dashboard.objects.get(slug="original-copy")
    original = Dashboard.objects.get(slug="original")
    assert [c["id"] for c in copy.layout] == ["a", "b"] and copy.layout == original.layout
    assert copy.owner == staff
    # A new dashboard that isn't a copy posts an empty layout and starts with no cards.
    plain = _posted_by_the_page(client.get(create).content.decode(), "df-form")
    assert client.post(create, {**plain, "name": "Fresh", "slug": "fresh"}).status_code == 302
    assert Dashboard.objects.get(slug="fresh").layout == []


def test_a_duplicate_leaves_out_cards_the_person_cant_read_and_says_so(client):
    """G1-1, G1-2: the create page carried the whole definition of a card whose data
    the person can't open (its filter values, its channel), and Save was then
    refused with no message. The copy leaves such a card out, as the board page
    hides its definition, and says how many it left out."""
    from apps.dashboards.models import Dashboard
    from apps.dashboards.tests.test_dashboards import DS_STAFF

    reader = User.objects.create_user(username="dup-reader", password="pw-123456")
    client.force_login(reader)
    secret = {"field": "path", "op": "=", "value": "/DUPSECRETPATH"}
    layout = [
        {"id": "note", "type": "text", "x": 0, "y": 0, "w": 3, "h": 2, "options": {"markdown": "hello"}},
        {"id": "xs", "type": "metric", "dataset": DS_STAFF, "filter_tree": secret, "agg": "count",
         "x": 3, "y": 0, "w": 3, "h": 2, "title": "Staff only", "options": {"listen": {"channel": "dupchan"}}},
    ]
    Dashboard(name="Shared", slug="shared", layout=layout, shared_with_everyone=True).save()
    create = reverse("dashboards/boards-create")
    html = client.get(create, {"from": "shared"}).content.decode()
    assert "DUPSECRETPATH" not in html and "dupchan" not in html and DS_STAFF not in html
    from html import unescape

    assert "1 card(s) whose data you can't open were left out" in unescape(html)
    resp = client.post(f"{create}?from=shared", _posted_by_the_page(html, "df-form"))
    assert resp.status_code == 302, resp.content.decode()[:600]
    assert [c["id"] for c in Dashboard.objects.get(slug="shared-copy").layout] == ["note"]


def test_a_duplicate_of_a_card_stored_with_a_publish_it_cant_send_saves_without_it(client, staff):
    """G1-2: a single stat stored with a publish (before 6ee0f19) made the copy fail."""
    from apps.dashboards.models import Dashboard

    stat = {"id": "s", "type": "metric", "dataset": DS, "filter_tree": {}, "agg": "count",
            "x": 0, "y": 0, "w": 3, "h": 2, "options": {"publish": "old"}}
    d = Dashboard(name="Legacy", slug="legacy", layout=[])
    d.save()
    Dashboard.objects.filter(pk=d.pk).update(layout=[stat])
    create = reverse("dashboards/boards-create")
    html = client.get(create, {"from": "legacy"}).content.decode()
    resp = client.post(f"{create}?from=legacy", _posted_by_the_page(html, "df-form"))
    assert resp.status_code == 302, resp.content.decode()[:600]
    copy = Dashboard.objects.get(slug="legacy-copy")
    assert [c["id"] for c in copy.layout] == ["s"] and "publish" not in copy.layout[0].get("options", {})


def test_a_refused_copied_layout_says_why(client, staff):
    """G1-2: the layout is a hidden field, and its errors were rendered nowhere."""
    create = reverse("dashboards/boards-create")
    posted = _posted_by_the_page(client.get(create).content.decode(), "df-form")
    bad = [{"id": "s", "type": "metric", "dataset": DS, "agg": "count", "options": {"publish": "new"}}]
    resp = client.post(create, {**posted, "name": "Bad", "slug": "bad", "layout": json.dumps(bad)})
    assert resp.status_code == 200
    assert "nothing to send" in resp.content.decode()


def test_what_a_duplicate_left_out_is_said_once(client):
    """G2-3: the message was added on the create page and again on Save, so the
    dashboards list repeated it after the copy was made."""
    from html import unescape

    from apps.dashboards.models import Dashboard
    from apps.dashboards.tests.test_dashboards import DS_STAFF

    reader = User.objects.create_user(username="dup-reader2", password="pw-123456")
    client.force_login(reader)
    layout = [
        {"id": "note", "type": "text", "x": 0, "y": 0, "w": 3, "h": 2, "options": {"markdown": "hello"}},
        {"id": "xs", "type": "metric", "dataset": DS_STAFF, "agg": "count", "x": 3, "y": 0, "w": 3, "h": 2},
    ]
    Dashboard(name="Shared", slug="shared", layout=layout, shared_with_everyone=True).save()
    create = reverse("dashboards/boards-create")
    html = client.get(create, {"from": "shared"}).content.decode()
    said = "whose data you can't open were left out"
    assert unescape(html).count(said) == 1
    after = client.post(f"{create}?from=shared", _posted_by_the_page(html, "df-form"), follow=True)
    assert after.redirect_chain and said not in unescape(after.content.decode())
