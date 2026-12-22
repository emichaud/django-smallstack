"""A viewed dashboard links only its own stylesheet (page-experience PX-4).

``dashboards.css`` was one 195 KB sheet (37 KB gzipped), render-blocking on
/smallstack/, and 97% of it styled other pages: the builder, metric and report
forms, goals, playlists, settings, lists. It is three sheets now:

- ``dashboards.css``: what a viewed dashboard draws (the only one the dashboard
  page links);
- ``dashboards-pages.css``: the app's other pages, linked after it by each of them;
- ``dashboards-editor.css``: the card editor and edit mode, loaded with the
  card editor's files (``EDITOR_MEDIA``) or linked by the builder pages.

These checks hold the wiring, and that no rule of the other two sheets styles
only markup the dashboard page draws (it would be missing there).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from apps.dashboards.models import Dashboard
from apps.dashboards.templatetags.dashboard_tags import EDITOR_MEDIA

APP = Path(__file__).resolve().parents[1]
CSS = APP / "static/dashboards/css"
TEMPLATES = APP / "templates"
VIEW = "dashboards/css/dashboards.css"
PAGES = "dashboards/css/dashboards-pages.css"
EDITOR = "dashboards/css/dashboards-editor.css"


def _rules(text: str) -> list[str]:
    """Every style rule's selector list in *text* (those inside @media too)."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out, depth, start, preludes = [], 0, 0, []
    for i, ch in enumerate(text):
        if ch == "{":
            preludes.append(text[start:i].strip())
            depth += 1
            start = i + 1
        elif ch == "}":
            depth -= 1
            prelude = preludes.pop()
            if not prelude.startswith("@") and not (preludes and preludes[-1].startswith("@keyframes")):
                out.append(prelude)
            start = i + 1
        elif ch == ";":
            start = i + 1
    return out


def _classes(selector: str) -> set[str]:
    return set(re.findall(r"\.(-?[_a-zA-Z][_a-zA-Z0-9-]*)", selector))


def _drawn_on_the_dashboard_page() -> set[str]:
    """Class names in the markup a viewed dashboard draws: its templates and the
    cards (cells/), and the scripts that add classes to it."""
    d = TEMPLATES / "dashboards"
    files = [d / "dashboard.html", d / "admin_home.html", d / "includes/dashboard_controls.html"]
    files += [d / "partials/cell_links.html"]
    # What a viewer opens in the stat modal without the editor (G4-2): the header
    # menu's Share, and a card's drill-down. Duplicate and Archive aren't here:
    # their wrapper links its own sheets (test_confirmations_bring_their_sheets).
    files += [d / "partials/share_dialog.html"]
    files += [d / f"partials/drill_{name}.html" for name in ("rows", "rate", "error")]
    files += sorted((d / "cells").glob("*.html"))
    files += [APP / "static/dashboards/js/cards.js", APP / "static/dashboards/js/about-info.js"]
    names: set[str] = set()
    for f in files:
        text = re.sub(r"\{[{%].*?[%}]\}", " ", f.read_text(encoding="utf-8"))
        names |= set(re.findall(r"[a-z][a-z0-9]*(?:[-_][a-z0-9]+)+|[a-z]{3,}", text))
    return names


def test_no_rule_of_the_other_sheets_styles_only_the_dashboard_pages_markup() -> None:
    drawn = _drawn_on_the_dashboard_page()
    # Edit mode's own states: dashboard.js sets them once the editor's files are in.
    editing = {"dash-editing", "dash-editing-page", "dash-just-added"}
    misplaced = []
    for sheet in ("dashboards-pages.css", "dashboards-editor.css"):
        for prelude in _rules((CSS / sheet).read_text(encoding="utf-8")):
            for selector in prelude.split(","):
                names = _classes(selector)
                if names and names <= drawn and not names & editing:
                    misplaced.append(f"{sheet}: {selector.strip()}")
    assert not misplaced, "rules the viewed dashboard needs, in a sheet it doesn't link:\n" + "\n".join(misplaced)


@pytest.mark.django_db
def test_the_dashboard_page_links_only_its_own_sheet(admin_client) -> None:
    Dashboard(name="Split", slug="css-split", layout=[]).save()
    for path in ("/smallstack/dashboards/d/css-split/", "/smallstack/"):
        html = admin_client.get(path, SERVER_NAME="localhost").content.decode()
        head = html.split('id="dash-card-media"')[0]
        assert f'href="/static/{VIEW}"' in head, path
        assert "dashboards-pages.css" not in head and "dashboards-editor.css" not in head, path
        listed = re.search(r'<script id="dash-card-media" type="application/json">(.*?)</script>', html, re.S)
        media = json.loads(listed.group(1))
        assert media["css"][0] == f"/static/{EDITOR}", media["css"]


def test_the_editor_sheet_comes_with_the_card_editor() -> None:
    assert EDITOR_MEDIA["css"][0] == EDITOR


def test_every_other_page_links_the_pages_sheet_after_it() -> None:
    """After dashboards.css, or after the editor sheet on a page that draws the
    builder's form pieces too: the order the rules had in the one sheet (the shared
    form rules, ``.mb-field``, came before the pages' own)."""
    def link(sheet: str) -> str:
        return '<link rel="stylesheet" href="{% static \'' + sheet + "' %}\">"

    missing = []
    for path in sorted(Path(APP.parent).glob("*/templates/**/*.html")):
        text = path.read_text(encoding="utf-8")
        if link(VIEW) not in text or path == TEMPLATES / "dashboards/dashboard.html":
            continue
        if link(VIEW) + link(PAGES) not in text and link(VIEW) + link(EDITOR) + link(PAGES) not in text:
            missing.append(str(path.relative_to(APP.parent)))
    assert not missing, missing


@pytest.mark.django_db
def test_the_component_builder_page_links_all_three(admin_client) -> None:
    html = admin_client.get("/smallstack/dashboards/components/new/", SERVER_NAME="localhost").content.decode()
    for sheet in (VIEW, PAGES, EDITOR):
        assert f'href="/static/{sheet}"' in html, sheet
    assert html.index(VIEW) < html.index(EDITOR) < html.index(PAGES)


def test_dashboards_assets_brings_both_sheets() -> None:
    from apps.dashboards.templatetags.dashboard_tags import dashboards_assets

    html = str(dashboards_assets())
    assert html.index(VIEW) < html.index(PAGES)


def test_the_viewed_sheet_stays_small() -> None:
    """It is render-blocking on /smallstack/: a budget, so it doesn't grow back."""
    size = (CSS / "dashboards.css").stat().st_size
    assert size < 72_000, f"dashboards.css is {size} bytes"


def test_confirmations_bring_their_sheets() -> None:
    """Duplicate… and Archive… (a viewed dashboard's ⋯ menu) draw their bodies in a
    wrapper that links the view and pages sheets itself, so they're styled there."""
    wrapper = next(Path(APP.parent).glob("*/templates/smallstack_dashboards/crud/owned_confirm_modal.html"))
    text = wrapper.read_text(encoding="utf-8")
    assert text.index(VIEW) < text.index(PAGES)
