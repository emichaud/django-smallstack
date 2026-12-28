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
    table = html[html.index('<div class="sr-only"><table>') :]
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


# -- evaluation 56 round 2 (H2-3): a non-finite value is a gap; a huge one still draws --------------


@pytest.mark.parametrize("bad", [math.inf, -math.inf, math.nan])
@pytest.mark.parametrize("kind", ["line", "bar"])
def test_a_non_finite_value_is_a_gap_not_a_500(bad, kind):
    html = render([("a", 1), ("b", bad), ("c", 3)], label="Change", kind=kind)
    assert "nan" not in html.lower() and "inf" not in html.lower()
    ctx = series_chart_context([("a", 1), ("b", bad), ("c", 3)], kind=kind)
    assert [r["y"] for r in ctx["rows"]] == [1.0, None, 3.0]
    assert ctx["rows"][1]["display"] == "—"


def test_an_infinite_decimal_is_a_gap_too():
    from decimal import Decimal

    ctx = series_chart_context([("a", Decimal("Infinity")), ("b", Decimal("2"))])
    assert [r["y"] for r in ctx["rows"]] == [None, 2.0]


@pytest.mark.parametrize("kind", ["line", "bar"])
def test_huge_magnitudes_draw_in_the_box_and_read_short(kind):
    ctx = series_chart_context([("a", 1e308), ("b", -1e308), ("c", 0)], kind=kind, fmt="currency")
    coords = [float(v) for seg in ctx["lines"] for pt in seg.split() for v in pt.split(",")]
    coords += [float(b[k]) for b in ctx["bars"] for k in ("x", "y", "w", "h")]
    assert coords and all(math.isfinite(v) and -1 <= v <= 601 for v in coords), coords
    assert ctx["high"] == "$1e+308" and ctx["low"] == "-$1e+308"
    assert len(ctx["summary"]) < 200
    html = render([("a", 1e308), ("b", -1e308)], kind=kind)
    assert "nan" not in html


def test_the_hidden_table_sits_in_an_sr_only_wrapper():
    """H2-4: ``.sr-only`` on a <table> can't take its width away (a table is as
    wide as its content), so it is on a wrapper div."""
    html = render([("/a/very/long/unbroken/path/" * 4, 1)], label="Requests by path")
    assert '<table class="sr-only"' not in html
    assert '<div class="sr-only"><table><caption>Requests by path</caption>' in html
