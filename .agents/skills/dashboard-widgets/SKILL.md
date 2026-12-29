---
name: dashboard-widgets
description: "Dashboard widget protocol: DashboardWidget class, Explorer vs standalone registration, data layer, REST API"
license: MIT
metadata:
  source: "docs/skills/dashboard-widgets.md"
  section: "Available Skills"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/dashboard-widgets.md` by `make skills-index` — edit the source, not this file.

# Skill: Dashboard Widgets

> **Not the same as stat cards.** This skill is the **data protocol** behind the
> central `/smallstack/` dashboard — a registry of `DashboardWidget` objects. If
> you want the clickable **metric tiles** at the top of an app's *own* dashboard
> page (and their drill-down modals), that's the `{% stat_card %}` tag — see
> **[dashboard-cards.md](dashboard-cards.md)**. The two compose but are distinct.

SmallStack's dashboard (`/smallstack/`) is assembled from a registry of widgets. Apps publish widgets either by attaching them to an Explorer-registered `ModelAdmin`, or by registering standalone widgets in their `AppConfig.ready()`. The same data layer also powers the per-group/per-app widget toggle in Explorer and a REST API endpoint.

## Overview

Two widget sources feed one collector:

1. **Explorer widgets** — `ModelAdmin` classes declare `explorer_dashboard_widgets = [MyWidget()]`. The Explorer registry discovers them automatically (same pattern as `explorer_displays`, `explorer_list_accessories`).
2. **Standalone widgets** — apps without an Explorer model register via `dashboard.register(widget)` in `AppConfig.ready()`.

The data layer (`get_widget_contexts()`) collects from both, sorts by `order`, and returns rich context dicts. Consumers:

- **The `/smallstack/` page** — with `apps.dashboards` installed (the default) it is a **grid dashboard**: the system `Dashboard` row `system_key="smallstack"`, one `widget` card per published widget. Staff drag, resize and remove cards (**Edit layout**), and can add metric, trend and note cards next to them. See [The `/smallstack/` page is a dashboard](#the-smallstack-page-is-a-dashboard) below
- **Fallback view** — without `apps.dashboards`, `SmallStackDashboardView` renders the fixed grid `smallstack/dashboard.html`
- **Any dashboard** — the `widget` card type ("App card" in Add card) places one widget on any dashboard (staff only). Its pickers list the project's own widgets under *This app's widgets*, then SmallStack's under *SmallStack system widgets* (`components.widget_choices()`, split on `template_hygiene.FRAMEWORK_APPS`), as the dataset pickers do. A widget with `on_dashboard = False` is offered there but never placed on `/smallstack/`
- **Mixin** — `DashboardWidgetsMixin` adds `widgets` to any template context
- **API** — `GET /api/dashboard/widgets/` serves widget data as JSON

## File Locations

```
apps/smallstack/
├── displays.py                    # DashboardWidget base class
├── dashboard.py                   # Registry, data layer, mixin, API view
├── dashboard_widgets.py           # Built-in standalone widgets (Backups, Help)
├── apps.py                        # Registers standalone widgets in ready()
├── views.py                       # SmallStackDashboardView
├── templates/smallstack/
│   ├── dashboard.html             # Default dashboard template
│   └── widgets/
│       └── card.html              # Card partial (widget_type="card")
└── static/smallstack/css/
    └── components.css             # Dashboard widget grid + card styles

apps/explorer/
├── registry.py                    # ExplorerSite.get_dashboard_widgets()
├── apps.py                        # Registers Explorer meta-widget
└── views.py                       # ExplorerIndexView — widget toggle
```

## The DashboardWidget Class

Lives in `apps/smallstack/displays.py`. Subclass it and override `get_data()`:

```python
from apps.smallstack.displays import DashboardWidget

class ActivityDashboardWidget(DashboardWidget):
    title = "Activity"
    icon = '<svg viewBox="0 0 24 24" ...>...</svg>'
    order = 20
    url_name = "activity:dashboard"

    def get_data(self, model_class=None):
        from django.utils import timezone
        now = timezone.now()
        total = model_class.objects.count()
        recent = model_class.objects.filter(
            timestamp__gte=now - timezone.timedelta(hours=24)
        ).count()
        return {
            "headline": f"{total:,} requests",
            "detail": f"{recent:,} in last 24h",
        }
```

### Class Attributes

| Attribute | Type | Default | Description |
|-----------|------|---------|-------------|
| `title` | `str` | `""` | Label shown above the headline |
| `icon` | `str` | `""` | SVG icon markup (trusted HTML, `mark_safe`'d automatically) |
| `order` | `int` | `50` | Sort order among widgets (lower = earlier) |
| `widget_type` | `str` | `"card"` | The whole card's template, `smallstack/widgets/<type>.html`. `"card"`, the only one shipped, is the standard frame (border, status edge, icon, title, link) |
| `template_name` | `str` | `""` | **The card's body**, rendered inside that frame in place of the headline and detail. See [A widget with its own card](#a-widget-with-its-own-card) |
| `media` | `dict` | `{}` | `{"css": [...], "js": [...]}` static files the body needs, loaded with the card types' (`component_media()`) on a dashboard that shows the widget, and in edit mode |
| `default_size` | `tuple[int, int] \| None` | `None` | `(columns, rows)` a new grid card of this widget takes (Add card, and the `/smallstack/` board's placement). `None`: 3 columns per `span`, 2 rows |
| `span` | `int` | `1` | CSS grid column span (1 = normal, 2 = wide) |
| `url_name` | `str \| None` | `None` | Named URL; overrides the auto-resolved Explorer list URL |
| `url_kwargs` | `dict \| None` | `None` | kwargs for `reverse()` |
| `group` | `str \| None` | `None` | Group name for filtered views (standalone widgets only — Explorer widgets inherit group from `ModelInfo`) |
| `on_dashboard` | `bool` | `True` | Surface on main `/smallstack/` dashboard. Set `False` to scope a widget to its group/app/model page only. May be a property for a card that belongs there only once a feature is turned on (`apps/access/dashboard_widgets.py`, `AccessReviewWidget`): it is placed the first time it answers `True` and stays. Keep it settings-only — the board's sync asks on every load and must stay query-free |
| `visible_to(user)` | method | everyone | The widget's own gate. The shared `/smallstack/` board (and any system board) **leaves the card out** for a viewer the widget refuses; a saved dashboard's widget cell renders a restricted message instead of the numbers. Gate anything that shows account or access data (the Users card asks for `accounts.view_user`) |

### Methods

- **`get_data(model_class=None) -> dict`** — Return widget data. For `widget_type="card"`, the template reads `headline`, `detail`, and optionally `status`: `ok` / `warning` / `error` (or the same three as `operational` / `degraded` / `down`), which colour the headline and the card's edge. Any additional keys (e.g. `extra`) pass through to the API but are ignored by the standard card; a widget with its own `template_name` reads whatever it returns. For Explorer widgets, `model_class` is the registered Django model. For standalone widgets, it is `None`.

- **`get_rows(model_class=None) -> list[dict] | None`** — Optional: the rows behind the card, as a table. Its card on a grid dashboard then offers **Download data (CSV)** in its ⋯ menu, and `dashboard_snapshot` carries the rows. See *Rows for Download data* below. Default returns `None` (no download).

- **`get_api_extras(model_class=None) -> dict | None`** — Return additional API-only data merged into the serialized widget's `data` field. Override only when extras are expensive to compute and you don't want them slowing HTML renders. Default returns `None` Like `get_data()`, it may take `user=` (the caller), so a count can be theirs.

### URL Resolution

Priority:
1. `widget.url_name` (with `widget.url_kwargs`) if set
2. Explorer model list URL (e.g. `/explorer/monitoring/heartbeat/`) for Explorer widgets
3. `None` (card renders unlinked)

## A widget with its own card

The standard card is a headline and a detail line. A widget that needs more — a
top-N list, a small table, a sparkline, a status grid — brings its own body and
keeps the framework's frame:

```python
class RushingLeadersWidget(DashboardWidget):
    title = "Rushing leaders"
    icon = '<svg ...>...</svg>'
    template_name = "myapp/widgets/leaders.html"   # the body, inside the standard frame
    media = {"css": ["myapp/css/widgets.css"]}     # loaded on dashboard pages
    default_size = (4, 4)                          # a new card is 4 columns by 4 rows
    on_dashboard = False                           # offered in Add card, not placed on /smallstack/

    def get_data(self, model_class=None):
        leaders = [...]
        return {
            "headline": leaders[0]["value"] if leaders else "—",   # still the widget's one number
            "detail": "Top five this season",
            "rows": leaders,                                    # whatever the template reads
        }
```

```django
{# myapp/templates/myapp/widgets/leaders.html — context: widget, data, ctx #}
<ol class="myapp-leaders">
  {% for row in data.rows %}<li>{{ row.label }} <span>{{ row.value }}</span></li>{% endfor %}
</ol>
```

- **The frame stays SmallStack's.** Border, status edge (`data.status`), icon, title,
  link, `visible_to`, a card's colour rules and the restricted/error states work as for
  any widget, on every palette. The body goes in `<div class="widget-body">`.
- **The whole card opens the widget's page** (`url_name` or the Explorer list): the
  title is the link, stretched over the card. Links and buttons in the body sit above
  it and open their own, so a top-N list can link each row.
- **Keep returning a `headline`.** It's the widget's one number: colour rules
  (`widget_number`), `GET /api/dashboard/widgets/` and dashboard snapshots read it,
  not your template.
- **A template that fails** shows "This widget failed to load." in the card and logs a
  warning (`render_widget_body`); the page and the other cards carry on.
- **Theme tokens only** in the body's CSS (`var(--card-bg)`, `var(--primary)`,
  `var(--body-quiet-color)`…), never hex — see `modern-dark-theme.md`. Scripts go in
  `media["js"]`, never inline (the CSP refuses them).
- **Where it renders:** grid dashboards (the `/smallstack/` board, any saved dashboard,
  `card_preview`) and the fallback `smallstack/dashboard.html`, through the
  `{% widget_body ctx as body %}` tag in `smallstack/widgets/card.html`.

## Rows for Download data

A widget renders its own markup, so on a grid dashboard its card (the *Info card*,
card type `widget`) has no table behind it: no **Download data** in the card's ⋯ menu.
A widget whose card shows a list (a leaderboard, the top five of something) can supply
the list as rows:

```python
class PassingLeaders(DashboardWidget):
    title = "Top passing TDs"
    template_name = "sportsdata/widgets/leaders.html"

    def leaders(self):
        return Player.objects.order_by("-passing_tds")[:5]

    def get_data(self, model_class=None):
        top = self.leaders()
        return {"headline": f"{top[0].name} {top[0].passing_tds}", "leaders": top}

    def get_rows(self, model_class=None, user=None):
        return [
            {"Rank": n, "Player": p.name, "Team": p.team, "TDs": p.passing_tds}
            for n, p in enumerate(self.leaders(), start=1)
        ]
```

- **One dict per row**, its keys the column headings, in order. Values: text, numbers,
  dates or `None`. Anything else than a list of dicts is refused (the card's download
  says the widget failed), never half-written.
- **`user=`** is passed when the method accepts it, as for `get_data`: return only what
  the viewer may see. The widget's `visible_to` still gates the card and its download.
- **Only a widget that overrides `get_rows` offers the download** (`widget_has_rows`,
  told without running the query, so the dashboard page stays cheap). A status or count
  widget leaves it out: its headline isn't a table.
- **What else it feeds:** the card's entry in `dashboard_snapshot` /
  `boards/<slug>/values/` carries the widget's `headline`, `detail`, `status` and these
  `rows` (the info card's `values` hook, `components.widget_values`). There is no
  **Download rows**: a widget isn't over a dataset, so it has no drill-down.

**A widget or a card type?** A card type (`register_component_type`, `card-types.md`)
is a design over *any* dataset or metric: people pick the data and options in the
builder, and agents can author it. A widget is one card an app owns end to end — its
own query, its own markup, no options. Try a new design as a widget; promote it to a
card type when people want it over their own data.

## Registering Widgets

### Explorer widgets (on ModelAdmin)

```python
# apps/activity/explorer.py
from apps.explorer.registry import explorer
from apps.smallstack.displays import DashboardWidget
from .admin import RequestLogAdmin
from .models import RequestLog

class ActivityDashboardWidget(DashboardWidget):
    title = "Activity"
    icon = "<svg>...</svg>"
    order = 20
    url_name = "activity:dashboard"

    def get_data(self, model_class=None):
        return {"headline": f"{model_class.objects.count():,} requests",
                "detail": "last 24h"}

RequestLogAdmin.explorer_dashboard_widgets = [ActivityDashboardWidget()]
explorer.register(RequestLog, RequestLogAdmin, group="Monitoring")
```

A single admin class can publish multiple widgets — `explorer_dashboard_widgets` is a list.

### Standalone widgets (no Explorer model)

```python
# apps/smallstack/apps.py
from django.apps import AppConfig

class SmallstackConfig(AppConfig):
    name = "apps.smallstack"

    def ready(self):
        from apps.smallstack import dashboard
        from .dashboard_widgets import BackupsDashboardWidget, HelpDashboardWidget
        dashboard.register(BackupsDashboardWidget())
        dashboard.register(HelpDashboardWidget())
```

Standalone widgets are great for things that have no canonical Django model (docs/help, filesystem backups, meta-widgets like "Explorer" itself).

### Third-party packages

Packages register their widgets in their own `AppConfig.ready()` — the base doesn't need to know about them. The ordering convention is:

| Order | Widget |
|-------|--------|
| 10 | Status (heartbeat) |
| 20 | Activity |
| 30 | Users |
| 40 | Backups |
| 50 | Help & Docs |
| 60 | Explorer (meta) |
| 70+ | Third-party packages |

## Data Layer

### `get_widget_contexts(group=None, app=None, model=None, dashboard_only=False)`

Returns a sorted list of widget contexts:

```python
{
    "widget": <DashboardWidget>,
    "data": {"headline": "...", "detail": "...", ...},  # from get_data()
    "url": "/explorer/monitoring/heartbeat/",            # resolved URL
    "model_info": <ModelInfo>,                           # None for standalone
    "group": "Monitoring",
    "app_label": "heartbeat",
    "model_name": "heartbeat",
    "icon_safe": <SafeString>,                           # mark_safe'd icon
}
```

Filters:
- `group` — restrict to widgets whose group (Explorer: from `ModelInfo`; standalone: from `widget.group`) matches case-insensitively
- `app` — restrict to Explorer widgets on models with this `app_label`
- `model` — restrict to Explorer widgets on this model class
- `dashboard_only` — drop widgets with `on_dashboard=False`

**Widget visibility rules:**
- Main `/smallstack/` dashboard: `dashboard_only=True` — only top-level widgets
- Filtered views (group/app/model): `dashboard_only=False` — show all widgets scoped to that filter

### `DashboardWidgetsMixin`

Adds `widgets` to template context. Mirrors `ExplorerGroupMixin`:

```python
from django.views.generic import TemplateView
from apps.smallstack.dashboard import DashboardWidgetsMixin

class MyDashboardView(DashboardWidgetsMixin, TemplateView):
    template_name = "myapp/dashboard.html"
    widget_group = "Monitoring"    # optional
    widget_app = None              # optional
    widget_model = None            # optional
    widget_dashboard_only = None   # optional — auto-defaults
```

Auto-default for `widget_dashboard_only`: `True` when no filter is set (main dashboard), `False` when any filter is active (filtered view shows everything).

## API Endpoint

```
GET /api/dashboard/widgets/
Authorization: Bearer <staff-token>

Query params:
  ?group=Monitoring
  ?app=heartbeat
  ?dashboard_only=1

→ 200:
{
  "widgets": [
    {
      "title": "Activity",
      "icon": "<svg>...</svg>",
      "order": 20,
      "widget_type": "card",
      "span": 1,
      "on_dashboard": true,
      "url": "/activity/",
      "data": {
        "headline": "1,234 requests",
        "detail": "42 in last 24h",
        "extra": {"total": 1234, "last_24h": 42, "window_hours": 24}
      },
      "group": "Monitoring",
      "app_label": "activity",
      "model_name": "requestlog"
    }
  ]
}
```

Staff-only (`require_staff=True`). Wired in `config/urls.py` at `api-dashboard-widgets`.

### API Extras

Two ways to add richer data for API consumers that the HTML template will ignore:

**Inline** — add keys to `get_data()`'s return dict. The card template only reads `headline`/`detail`/`status`; everything else passes through:

```python
def get_data(self, model_class=None):
    return {
        "headline": "42 requests",
        "detail": "last 24h",
        "extra": {"total": 42, "window_hours": 24},  # API only
    }
```

**Separate method** — override `get_api_extras()` when the data is expensive and shouldn't run on page renders:

```python
def get_api_extras(self, model_class=None):
    return {"trend": compute_expensive_trend(model_class)}
```

The serializer merges `get_api_extras()` output into `data`.

## Explorer Widget Toggle

The Explorer group/app index pages (`/smallstack/explorer/?by=group&group=X`) detect widgets scoped to the active filter and surface a **Models | Widgets** toggle. The search bar filters both views (search models on the models tab, search widgets on the widgets tab).

Implementation is in `apps/explorer/views.py` (`ExplorerIndexView.get_context_data`) and `apps/explorer/templates/explorer/index.html`. The stat strip always shows Models/Records; adds a Widgets card when widgets exist.

## The `/smallstack/` page is a dashboard

`apps.dashboards` takes the page over in its `ready()` through the core seam
`apps.smallstack.dashboard.set_dashboard_page(view)`. `SmallStackDashboardView`
keeps the route and the staff check; it hands drawing to that view, and draws the
fixed grid when none is set. Publishing a widget is unchanged:

- **First visit:** `boards.system_dashboard("smallstack", …)` creates a shared,
  **staff-only** dashboard holding every widget with `on_dashboard=True`, in
  `order`, 3 columns × 2 rows each (`span=2` → 6 columns), four across.
- **Every visit:** `boards.sync_widgets(board)` places each **newly published**
  widget once, below the existing cards, and records its key in
  `Dashboard.offered_widgets`. A card staff **remove stays removed**; Add card →
  App card brings it back.
- **A widget whose app is disabled** (no longer registered) leaves both the layout
  and `offered_widgets`, so it **returns when the app does**, matching the old
  page, where it simply vanished.
- **`on_dashboard=False`** widgets are never placed automatically, but they can
  still be added by hand.
- **The period bar** appears only once a card reads a period (a metric or trend
  card). Widget cards ignore it.
- **The system dashboard can't be deleted or made personal**, on any surface. It
  is an ordinary `Dashboard` otherwise: `update_dashboard`, `dashboard_add_card`
  and the REST CRUD edit it like any other.

A downstream page can do the same with its own key:
`system_dashboard("ops_home", name="Ops")` returns a dashboard to render with
`dashboards/dashboard.html`, or embed with `{% dashboard %}`.

## Custom Dashboard Pages

Since the data layer is separate from presentation, you can throw away the default dashboard and build your own:

```python
# Option 1: mixin
class MyDashboardView(DashboardWidgetsMixin, TemplateView):
    template_name = "myapp/ops_dashboard.html"
    widget_group = "Monitoring"

# Option 2: direct function call
def my_view(request):
    contexts = get_widget_contexts(group="Monitoring")
    return render(request, "myapp/ops.html", {"widgets": contexts})

# Option 3: API consumer (React/etc.)
# fetch('/api/dashboard/widgets/?group=Monitoring')
```

## Extensibility

- **`template_name` + `media`** — a widget brings its own card body inside the standard frame ([A widget with its own card](#a-widget-with-its-own-card)). `widget_type` still swaps the whole card for `smallstack/widgets/{widget_type}.html`, frame included. `span` and `default_size` let a widget claim more of the grid.
- **Group/app/model filtered views** — `get_widget_contexts()` already supports these filters. URLs and templates can be added without touching the widget classes.

## Best Practices

1. **Attach widgets to Explorer models when one exists** — you get URL auto-resolution, group inheritance, and zero wiring
2. **Use standalone widgets for meta/system things** — help docs, filesystem backups, Explorer itself
3. **Set `on_dashboard=False` for granular widgets** — they show up on scoped views but don't clutter the main dashboard
4. **Order deliberately** — leave gaps (10, 20, 30) so third-party packages can slot in (15, 25, 35)
5. **Keep `get_data()` cheap** — it runs on every dashboard render. Move expensive computation to `get_api_extras()`
6. **Icons are trusted HTML** — keep them to inline `<svg>` markup, no external URLs
