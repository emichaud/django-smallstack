"""The shared filter-tree editor: it ships as static files, and the metric
builder loads it ahead of its own script (which calls into it)."""

import re

import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_editor_static_files_exist() -> None:
    assert finders.find("datasets/js/filter-tree.js")
    assert finders.find("datasets/css/filter-tree.css")


def test_editor_has_no_hard_coded_colours() -> None:
    path = finders.find("datasets/css/filter-tree.css")
    assert path
    css = open(path, encoding="utf-8").read()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hex colour literal in the shared editor's CSS"
    assert "var(--" in css


def test_metric_form_mounts_the_shared_editor(client, django_user_model) -> None:
    user = django_user_model.objects.create_user(username="staff", password="pw", is_staff=True)
    client.force_login(user)
    resp = client.get(reverse("dashboards/metrics-create"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "datasets/css/filter-tree.css" in html
    assert 'id="mb-tree"' in html
    # The shared script must be listed before the builder that calls it.
    assert "datasets/js/filter-tree.js" in html
    assert html.index("datasets/js/filter-tree.js") < html.index("dashboards/js/metric-builder.js")
    # The builder no longer carries its own copy of the tree editor.
    builder = open(finders.find("dashboards/js/metric-builder.js"), encoding="utf-8").read()
    assert "SmallStackFilterTree.create" in builder
    assert "function renderLeaf" not in builder


# --- evaluation 49 (T2-1, T2-2, T2-3, T2-10, G2-6, T2-5) ---------------------
# The behaviour is checked in a real browser by the harness
# (results/…/2026-12-05_datasets-dashboards/r2/B.md: layout.py, colors.py,
# behave.py); these pin the shipped files so a regression is visible here too.


def _static(path: str) -> str:
    found = finders.find(path)
    assert found, path
    return open(found, encoding="utf-8").read()


def test_toggles_keep_the_theme_focus_ring() -> None:
    """T2-2: an inset ring in the accent colour vanished on a pressed button
    (1.00:1). The editor must not redraw the theme's :focus-visible ring."""
    css = _static("datasets/css/filter-tree.css")
    assert not re.search(r":focus-visible[^{]*\{[^}]*outline", css), "the editor redraws the focus ring"
    assert "outline-offset: -" not in css


def test_pressed_toggles_use_the_shared_pressed_tokens() -> None:
    """T2-10: white on the accent fell below 4.5:1 on light accents; pressed
    chips, segments and the joiner use the theme's pressed pair instead."""
    core = _static("smallstack/css/core.css")
    for token in ("--pressed-bg:", "--pressed-fg:", "--pressed-border:", "--toggle-border:"):
        assert token in core, token
    css = _static("datasets/css/filter-tree.css")
    assert "var(--pressed-bg)" in css and "var(--pressed-fg)" in css and "var(--toggle-border)" in css
    assert "var(--button-fg)" not in css


def test_date_and_time_controls_are_never_squeezed() -> None:
    """T2-1: `min-width: 0` on the when select and the time inputs let them be
    squeezed to 27-54px. They keep their own width; the line wraps instead."""
    css = _static("datasets/css/filter-tree.css")
    assert ".ft-when > * { flex: 1 1 0; min-width: 0; }" not in css
    assert re.search(r"\.ft-when > select \{ flex: 0 0 auto; \}", css)
    assert re.search(r'\.ft-values input\[type="time"\] \{[^}]*min-width: 7\.75rem', css)


def test_builders_keep_focus_carry_conditions_and_guard_saves(client, django_user_model) -> None:
    js = _static("datasets/js/filter-tree.js")
    # T2-3: focus is put back by condition path and role after a redraw.
    assert "data-ft-path" in js and "data-ft-role" in js and "function refocus" in js
    for builder in ("dashboards/js/metric-builder.js", "dashboards/js/component-builder.js"):
        src = _static(builder)
        assert "guardSubmit: true" in src, builder  # T2-5
        assert "carry: carryTree" in src, builder  # G2-6
    user = django_user_model.objects.create_user(username="staff2", password="pw", is_staff=True)
    client.force_login(user)
    html = client.get(reverse("dashboards/metrics-create")).content.decode()
    # T2-3: the whole tree isn't re-read on every redraw; the Reads-as line is live.
    assert '<div id="mb-tree">' in html
    assert 'id="mb-tree-summary" aria-live="polite"' in html
