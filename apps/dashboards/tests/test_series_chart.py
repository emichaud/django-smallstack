"""{% series_chart %}: a themed, accessible chart for a computed series (evaluation 56, T1-2)."""

from __future__ import annotations

import math
import re
from datetime import date
from pathlib import Path

import pytest
from django.template import Context, Template

from apps.dashboards.charts import series_chart_context

DOC = Path(__file__).resolve().parents[3] / "docs" / "skills" / "dashboard-cards.md"
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")


def render(points, **opts):
    args = " ".join(f'{k}="{v}"' if isinstance(v, str) else f"{k}={v}" for k, v in opts.items())
    return Template("{% load dashboard_tags %}{% series_chart points " + args + " %}").render(
        Context({"points": points})
    )


def test_a_line_is_themed_accessible_and_breaks_at_gaps():
    html = render(
        [(date(2026, 1, d), v) for d, v in ((1, 10), (2, 12.5), (3, None), (4, 9), (5, 14))],
        label="Price",
        fmt="currency",
    )
    assert 'role="img"' in html and "<title id=" in html and 'aria-labelledby="' in html
    assert "Price: 5 points from 2026-01-01 to 2026-01-05; low $9.00, high $14.00, last $14.00." in html
    assert html.count("<polyline") == 2  # the None splits the line
    assert "var(--primary)" in html and "var(--card-border)" in html
    assert not HEX.search(html), "colours come from theme tokens only"
    # Every point, gaps too, is in the hidden table.
    table = html[html.index('<table class="sr-only">') :]
    assert table.count("<tr>") == 6 and "$12.50" in table and "—" in table
    assert "<script" not in html


def test_bars_start_at_zero_and_carry_titles():
    ctx = series_chart_context([("a", 3), ("b", -2), ("c", 5)], kind="bar", unit="jobs")
    assert [b["title"] for b in ctx["bars"]] == ["a: 3 jobs", "b: -2 jobs", "c: 5 jobs"]
    zero = ctx["baseline"]
    assert ctx["bars"][0]["y"] + ctx["bars"][0]["h"] == pytest.approx(zero)  # above the line
    assert ctx["bars"][1]["y"] == pytest.approx(zero)  # a negative hangs below it


def test_takes_a_metric_trends_points_and_pandas_nan():
    ctx = series_chart_context(
        [{"label": "Mon", "value": 2}, {"label": "Tue", "value": math.nan}, {"x": "Wed", "y": 4}]
    )
    assert [r["y"] for r in ctx["rows"]] == [2.0, None, 4.0]
    assert len(ctx["lines"]) == 2  # two lone points, each drawn as a stub


def test_empty_and_flat_and_bad_input():
    assert "No data to chart." in render([], label="X")
    assert "No data to chart." in render([("a", None)])
    flat = series_chart_context([("a", 5), ("b", 5)])
    assert flat["lines"] and "low 5, high 5" in flat["summary"]
    with pytest.raises(ValueError):
        series_chart_context([("a", 1)], kind="pie")
    with pytest.raises(ValueError):
        series_chart_context([1, 2, 3])


def test_the_skill_docs_example_runs_as_written():
    text = DOC.read_text(encoding="utf-8")
    section = text[text.index("## A chart for a series you computed") :]
    python = re.search(r"```python\n(.*?)```", section, re.S).group(1)
    django_tpl = re.search(r"```django\n(.*?)```", section, re.S).group(1)
    namespace: dict = {}
    exec(compile(python, str(DOC), "exec"), namespace)  # noqa: S102 — the doc's own example
    html = Template(django_tpl).render(Context(namespace["price_charts"]()))
    assert html.count('<figure class="series-chart"') == 2
    assert "Closing price: 6 points from 2026-12-01 to 2026-12-06; low $101.00, high $108.00, last $107.50." in html
    assert "3-day average: 6 points" in html and html.count("<polyline") == 2
