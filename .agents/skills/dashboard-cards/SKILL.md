---
name: dashboard-cards
description: "The stat-card standard: the {% stat_card %} tag, the global drill-down modal, and the render_stat_list helper for the metric tiles atop dashboard pages; {% series_chart %} for a themed chart of a series you computed"
license: MIT
metadata:
  source: "docs/skills/dashboard-cards.md"
  section: "Available Skills"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/dashboard-cards.md` by `make skills-index` — edit the source, not this file.

# Dashboard Cards & Drill-down Modals

The single standard for the metric tiles at the top of admin dashboards — and
the click-to-open drill-down modal behind them. Read this before adding stat
cards to any page; it replaces hand-written `.stat-card` markup and the
copy-pasted htmx wiring that used to drift between apps.

One tag renders the card. One global modal shows the drill-down. One helper
builds the drill-down body. You never author the markup, the `hx-*` attributes,
or the modal include by hand.

## TL;DR

```django
{% load theme_tags %}
<div class="stat-cards">
  {% stat_card value=total label="Users" title="All Users" detail_url="manage/users-stat-detail" detail_arg="total" %}
  {% stat_card value=active label="Active" state="success" %}
  {% stat_card value=avg_ms label="Avg Response" unit="ms" %}
</div>
```

The drill-down modal is already in `base.html` — there is **nothing to include**.
A clickable card's endpoint returns a stat list (see below).

> **A reusable KPI?** If the number should also appear on a dashboard, in a
> report, or be readable by an agent, store it as a **Metric** and render it
> with `{% metric_card "key" %}` (same card, same modal) — see
> [`dashboards.md`](dashboards.md). `{% stat_card %}` stays right for a value
> computed in the view for one page.

## The `{% stat_card %}` tag

`apps/smallstack/templatetags/theme_tags.py`. Three modes, picked by argument:

| Mode | Trigger | Renders |
|------|---------|---------|
| **Static** | neither `detail_url` nor `link_url` | a plain metric tile |
| **Drill-down** | `detail_url` (+ optional `detail_arg`) | clickable tile → opens the modal via htmx |
| **Navigation** | `link_url` (+ optional `link_arg`) | clickable tile → navigates to a full page |

Arguments:

| Arg | Purpose |
|-----|---------|
| `value` | The big number / metric (required). |
| `label` | Small mono caption under the value (required). |
| `title` | Modal heading in drill-down mode. Defaults to `label`. |
| `detail_url` / `detail_arg` | URL name (+ one positional arg) of the htmx drill-down endpoint. |
| `link_url` / `link_arg` | URL name (+ one positional arg) to navigate to. Use when the content is too large for a modal (a full table page). `detail_url` wins if both are set. |
| `state` | `success` \| `warning` \| `danger` \| `muted` — drives the accent stripe **and** the value color. Anything else is ignored. |
| `unit` | Small trailing unit after the value (e.g. `ms`). |

Drive `state` from data instead of `{% if %}` chains — the `yesno` filter is the
idiom for "color only when non-zero":

```django
{% stat_card value=fail_count label="Failures" state=fail_count|yesno:"danger,muted" detail_url="api_admin:stat_detail" detail_arg="fail" %}
```

## The drill-down body

A clickable card's endpoint returns an **HTML fragment** (no base template) that
htmx swaps into the modal. There are two shapes:

### Stat list (default — a list of entities)

Build rows with `stat_list_row()` and wrap with `render_stat_list()` from
`apps/smallstack/stat_lists.py`. This is the shared renderer — do **not**
hand-roll `format_html` row markup in your view.

```python
from apps.smallstack.stat_lists import render_stat_list, stat_list_row

@staff_member_required
def user_stat_detail(request, stat_type):
    users = User.objects.filter(is_active=True).order_by("username")
    rows = [
        stat_list_row(
            u.username,
            href=reverse("manage/users-update", args=[u.pk]),
            avatar=True,                       # True → initials from the name
            meta=u.email or "No email on file",
        )
        for u in users
    ]
    return render_stat_list(rows, empty="No active users.")
```

`stat_list_row(name, *, href=None, avatar=None, meta=None, count=None)`:

| Arg | Effect |
|-----|--------|
| `name` | Primary label (required). |
| `href` | Makes the row a link with a chevron. Omit → a non-navigable row. |
| `avatar` | Monogram circle. `True` derives initials from `name`; or pass an explicit string. |
| `meta` | Muted secondary text (email, access level, …). |
| `count` | Right-aligned numeric pill (tabular figures). |

`render_stat_list(rows, *, empty="Nothing to show.")` → the `HttpResponse` to
return. Empty input renders the `empty` message.

### Table (when the content is genuinely tabular)

For a log or grid, return a plain `<table>` instead — the modal styles tables
automatically (sticky header, zebra rows, hover) from `--primary`, no classes
needed. Reach for a table only when the data is columnar; prefer a stat list for
"a list of things you click through to."

```python
return render(request, "app/partials/stat_table.html", {"items": qs})
```

## Wiring it up (end to end)

```python
# urls.py
path("stats/<str:stat_type>/", user_stat_detail, name="manage/users-stat-detail"),
```

```django
{# template — the modal is global, so this is all you write #}
{% load theme_tags %}
<div class="stat-cards" style="margin-bottom: 24px;">
  {% stat_card value=dashboard_stats.total label="Total Users" title="All Active Users" detail_url="manage/users-stat-detail" detail_arg="total" %}
</div>
```

That's the whole pattern. See `apps/usermanager/views.py` (`user_stat_detail`),
`apps/tokenmgr/views.py` (`token_stat_detail`), and `apps/mcp/admin_views.py`
(`MCPAdminStatDetailView`) for live examples.

## Other things that open the modal

Something that isn't a stat card (a table value, a group, a delete icon) opens the same modal
declaratively, with no inline JavaScript:

```django
<button type="button" hx-get="{{ rows_url }}" hx-target="#stat-modal-body" hx-swap="innerHTML"
        data-stat-modal="Requests, this month" aria-haspopup="dialog">1,204</button>
<button type="button" data-stat-modal-close>Keep it</button>
```

`theme.js` opens the modal with the `data-stat-modal` title (an `<a>` doesn't navigate), and
`data-stat-modal-close` or the backdrop closes it. Use `window.openStatModal(title, trigger)`
only from your own script.

## A chart for a series you computed (`{% series_chart %}`)

Dashboards chart *metrics*. For a series your own code computes (a pandas result, a moving
average, a forecast, a metric's trend you post-processed) use `{% series_chart %}` from
`dashboard_tags`: a line or bar chart rendered server-side as an inline SVG. It uses only theme
tokens (`--primary` for the line or bars, `--card-border` for the baseline, `--body-quiet-color`
for the labels), so it is right on every palette in light and dark; it needs no JavaScript; and it
carries its own text alternative (a `<title>` summary: count, range, low, high, last; and a
visually hidden table of every point). Don't hand-build SVG for this.

The view hands the template a list of `(x, y)` pairs:

```python
# views.py: any computed series; here a 3-day moving average.
# In the view: context.update(price_charts()) in get_context_data.
from datetime import date, timedelta


def price_charts() -> dict:
    closes = [101.0, 103.5, 102.0, 106.25, 108.0, 107.5]
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(len(closes))]
    avg = [None, None] + [sum(closes[i - 2 : i + 1]) / 3 for i in range(2, len(closes))]
    return {"closes": list(zip(days, closes)), "moving_avg": list(zip(days, avg))}
```

```django
{% load dashboard_tags %}
<div class="card"><div class="card-body">
  {% series_chart closes label="Closing price" fmt="currency" %}
  {% series_chart moving_avg label="3-day average" fmt="currency" height=80 %}
</div></div>
```

| Argument | Default | Meaning |
|---|---|---|
| `points` | (required) | `(x, y)` pairs, or dicts with `label`/`x` and `value`/`y`, so `metric_trend(...)["points"]` goes in as it is. A `date` x shows as YYYY-MM-DD. `y` is a number, or `None`/NaN for a gap (a break in the line, no bar). Points are spaced evenly in the order given; at most 500 are drawn. |
| `label` | `""` | The caption, and the start of the summary. |
| `kind` | `"line"` | `"line"` or `"bar"` (bars start at 0, so negatives hang below the baseline). |
| `fmt`, `unit` | `"number"`, `""` | A metric's `format` and `unit`: `percent`, `currency`, `duration`, `compact`… |
| `height` | `120` | Pixels (40–600). The width is the container's. |

From pandas, pass `list(df["close"].items())` (index as x) or
`list(zip(df["day"], df["close"]))`; NaN becomes a gap. From Python without a template,
`apps.dashboards.charts.series_chart_context(points, label=…)` returns the same context for
`render_to_string("dashboards/includes/series_chart.html", ctx)`.

It is a picture of numbers, not a dashboard card: to put a chart on a dashboard, publish a card type
(`card-types.md`). It isn't the status page's last-hour strip either (`heartbeat/_hour_spark.html`),
which colours each minute by up/down state rather than drawing a value.

## Anti-patterns

❌ **Hand-writing the card markup + htmx wiring.** It drifts: someone forgets
`hx-target`, or `cursor: pointer`, or the modal include.

```django
<!-- ❌ don't -->
<div class="stat-card stat-card-clickable" style="cursor: pointer;"
     hx-get="{% url 'app:stat_detail' 'x' %}" hx-target="#stat-modal-body"
     onclick="openStatModal('X')">   <!-- and an inline handler, which the CSP wants gone -->
  <div class="stat-card-value">{{ n }}</div><div class="stat-card-label">X</div>
</div>
```

```django
<!-- ✓ do -->
{% stat_card value=n label="X" detail_url="app:stat_detail" detail_arg="x" %}
```

❌ **Including the modal on the page.** `smallstack/base.html` renders it with
`{% smallstack_modal %}`; an `{% include "smallstack/includes/stat_modal.html" %}`
on top gives the page two `#stat-modal` elements. Just use the tag. On a base
template of your own (not `smallstack/base.html`), call `{% smallstack_modal %}`
once near the end of `<body>`; it renders nothing if the request already has one.

❌ **Hand-rolling `format_html('<a class="stat-list-row">…')` in the view.** Use
`stat_list_row()` — it's XSS-safe and keeps every drill-down list identical.

❌ **A second modal implementation for a dashboard drill-down.** There is one:
the global stat modal. (The `.crud-modal` delete/bulk confirm and `.field-preview`
modals are separate on purpose — POST actions and field previews, not drill-downs.)

❌ **Hard-coded value colors** (`style="color: #e5534b"`). Use `state` — it stays
correct across all six palettes. See `modern-dark-theme.md`.

## Related skills

- `modern-dark-theme.md` — the palette-correct variable system these cards obey
- `admin-page-styling.md` — the broader component reference (buttons, tables, badges)
- `dashboard-widgets.md` — a different thing: the `DashboardWidget` **data
  protocol** that feeds the `/smallstack/` dashboard. These stat cards are the UI
  pattern for an app's own dashboard page; a `DashboardWidget` is a registrable
  data source for the central dashboard. They compose but are not the same.
- `htmx-patterns.md` — the htmx + partial-response conventions the drill-down uses
