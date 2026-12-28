"""A table header's label stays in its column (the dataset browser's ran over
the next one when its column was narrower than the label: "REQUEST COUNT ▲"
over "CREATED AT").

The label is its own element (.th-label). CRUD tables let it wrap, as they
always did; the dataset browser keeps headers on one line, so there it shortens
with an ellipsis while the sort arrow keeps its place. Every resizable header
clips what it holds, and the resize handle sits inside it so the clip doesn't
cut it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model

pytestmark = pytest.mark.django_db

APPS = Path(__file__).resolve().parents[2]
CSS = (APPS / "smallstack/static/smallstack/css/components.css").read_text()
BROWSE = (APPS / "datasets/static/datasets/css/templates/browse.css").read_text()


def _rule(css: str, selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, selector
    return match.group(1)


def test_a_header_clips_and_a_crud_label_still_wraps():
    header = _rule(CSS, ".crud-table thead th[data-field]")
    assert "overflow: hidden" in header and "nowrap" not in header  # CRUD headers wrap, as before
    assert "nowrap" not in _rule(CSS, ".th-label")
    assert "flex: none" in _rule(CSS, ".th-sort > [aria-hidden]")
    assert "right: 0" in _rule(CSS, ".col-resizer")  # inside the header, so the clip leaves it whole


def test_the_browsers_one_line_labels_shorten_with_an_ellipsis():
    label = _rule(BROWSE, ".ds-table .th-label")
    for prop in ("overflow: hidden", "text-overflow: ellipsis", "white-space: nowrap"):
        assert prop in label, prop
    assert "flex: none" in _rule(BROWSE, ".ds-table .th-link > [aria-hidden]")
    assert "min-width: 0" in BROWSE.split(".ds-table a.th-link:visited", 1)[1].split("}", 1)[0]


def test_every_sortable_header_wraps_its_label(client):
    client.force_login(get_user_model().objects.create_superuser("thl", "thl@example.com", "x"))
    html = client.get("/smallstack/datasets/browse/smallstack_api_tokens/?ordering=request_count").content.decode()
    assert '<a href="?ordering=-request_count" class="th-link table-link"' in html
    assert '<span class="th-label">Request count</span>' in html
    crud = client.get("/smallstack/manage/users/").content.decode()
    assert 'class="th-sort"' in crud and '<span class="th-label">' in crud
