"""A card's own link to a page (``options.more``): optional, any design, drawn
at the card's foot as "More →" or its own words, opening in a new tab if
asked. The address is a page of this site or an http(s) address."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from apps.dashboards.components import clean_more_link, more_link
from apps.dashboards.models import Component, Dashboard, Metric

pytestmark = pytest.mark.django_db

User = get_user_model()
DS = "smallstack_requests"


@pytest.fixture
def staff(client):
    user = User.objects.create_user("ml-staff", password="x", is_staff=True)
    client.force_login(user)
    return user


def _board(more, cell_type: str = "text") -> Dashboard:
    options = {"markdown": "hello"} if cell_type == "text" else {}
    if more is not None:
        options["more"] = more
    cell = {"id": "c", "type": cell_type, "x": 0, "y": 0, "w": 4, "h": 2, "options": options}
    if cell_type == "metric":
        Metric.objects.get_or_create(key="ml_requests", defaults={"name": "Requests", "dataset": DS})
        cell["metric"] = "ml_requests"
    d = Dashboard(name="Links", slug="ml-links", layout=[cell])
    d.save()
    return d


def _cell(client) -> str:
    return client.get("/smallstack/dashboards/d/ml-links/cells/c/").content.decode()


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("/smallstack/dashboards/", True),
        ("/reports/weekly/?q=1#top", True),
        ("https://example.com/report", True),
        ("http://example.com", True),
        ("javascript:alert(1)", False),
        ("//evil.example/x", False),
        ("/\\evil.example", False),
        ("mailto:ops@example.com", False),
        ("report.html", False),
    ],
)
def test_the_address_is_a_page_of_this_site_or_an_http_address(url, ok):
    link, problems = clean_more_link({"url": url})
    assert (not problems) is ok, problems
    if ok:
        assert link == {"url": url}


def test_the_rest_of_the_link_is_checked_and_tidied():
    assert clean_more_link({"url": "  /x/  ", "label": "More", "new_tab": False}) == ({"url": "/x/"}, [])
    assert clean_more_link({"url": "/x/", "label": " Next ", "new_tab": True}) == (
        {"url": "/x/", "label": "Next", "new_tab": True},
        [],
    )
    assert clean_more_link({"url": ""}) == (None, [])  # a blank address: no link
    assert clean_more_link(None) == (None, [])
    _, problems = clean_more_link({"url": "/x/", "label": "x" * 41, "new_tab": "yes", "target": "_top"})
    assert problems == [
        ": unknown key(s) ['target']",
        ".label: text, at most 40 characters",
        ".new_tab: true or false",
    ]
    assert clean_more_link("/x/")[1] == [": {url, label?, new_tab?}"]


def test_any_design_draws_it_at_its_foot(client, staff):
    _board({"url": "/smallstack/help/"})
    html = _cell(client)
    assert '<a class="dash-more" href="/smallstack/help/">More<svg' in html
    assert "target=" not in html and "rel=" not in html  # this site, this tab
    assert html.rstrip().endswith("</a>")  # after the card, at its foot


def test_its_own_words_and_a_new_tab(client, staff):
    _board({"url": "https://example.com/standings", "label": "Full standings", "new_tab": True}, "metric")
    html = _cell(client)
    assert 'href="https://example.com/standings" target="_blank" rel="noopener">Full standings<svg' in html
    assert '<span class="sr-only"> (opens in a new tab)</span>' in html


def test_no_link_unless_one_is_set(client, staff):
    _board(None)
    assert "dash-more" not in _cell(client)


def test_a_bad_link_is_refused_on_save_and_a_blank_one_removed(staff):
    with pytest.raises(ValidationError, match=r"layout\[0\]\.options\.more\.url: a page of this site"):
        _board({"url": "javascript:alert(1)"})
    d = _board({"url": "", "label": "More"})
    assert "more" not in d.layout[0]["options"]
    d.delete()
    d = _board({"url": "/x/", "label": "More"})
    assert d.layout[0]["options"]["more"] == {"url": "/x/"}  # the default label isn't stored


def test_a_saved_card_carries_its_link(staff):
    Metric(key="ml_saved", name="Requests", dataset=DS).save()
    card = Component(name="Total", type="metric", metric="ml_saved", options={"more": {"url": "/x/", "label": "Next"}})
    card.save()
    assert more_link(card.as_cell()) == {"url": "/x/", "label": "Next", "new_tab": False, "external": False}


def test_a_stored_link_that_no_longer_passes_isnt_drawn():
    assert more_link({"options": {"more": {"url": "javascript:x"}}}) is None
