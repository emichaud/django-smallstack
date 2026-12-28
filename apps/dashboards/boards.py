"""Dashboards at run time — a stored layout turned into cards and values.

- :func:`render_cell` — one cell's HTML through the component registry. The
  one rendering seam: the dashboard page's lazy cells use it, and so can a
  downstream page that shows a dashboard its own way.
- :func:`board_values` — every cell evaluated, as JSON (REST + MCP).
- :func:`board_attention` — the cells whose threshold says look at me.
- :func:`board_embed` — a dashboard laid out for any page (``{% dashboard %}``).
- :func:`board_cards` / :func:`cell_value` — its cards as table rows, and one
  card's headline value (the settings page's table).

Each takes the ``request`` whose user the numbers are for; a cell the user
may not read renders or reports as restricted, never as a number.
"""

from __future__ import annotations

import copy
import json
import logging
from contextlib import nullcontext
from typing import Any, Optional

from django.core.files.uploadedfile import UploadedFile
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.safestring import SafeString, mark_safe

from apps.datasets.filter_tree import FilterTreeError, and_trees
from apps.smallstack.scopes import seen_by, writing_as

from .components import (
    SOURCE_KEYS,
    CellContext,
    cell_key,
    cell_source,
    cell_title,
    drop_inert_publish,
    get_component_type,
    heard_channel,
    inline_source,
    is_inline,
    link_warnings,
    listened_narrow,
    mismatch_warnings,
    more_link,
    sent_channel,
    source_rows_url,
    without_defaults,
)
from .forms import DashboardPictureForm
from .metrics import evaluate, group_values, may_read
from .models import Dashboard, Metric, metric_key_from_name
from .periods import period_heading

logger = logging.getLogger(__name__)


def cell_period(cell: dict[str, Any], period: Optional[str]) -> Optional[str]:
    """The period *cell* evaluates for: the dashboard's, unless the cell is
    pinned to all time (``use_period: false``)."""
    return period if cell.get("use_period", True) is not False else None


def render_cell(
    dashboard: Dashboard, cell: dict[str, Any], request: HttpRequest, period: Optional[str], narrow: str = ""
) -> str:
    """One cell's inner HTML. Never raises for a broken cell — an unknown
    type, a deleted metric or a failing build renders an error card instead,
    so one bad cell can't take the dashboard down."""
    ct = get_component_type(str(cell.get("type", "")))
    base: dict[str, Any] = {"cell": cell, "dashboard": dashboard, "request": request}
    if ct is None:
        return render_to_string(
            "dashboards/cells/error.html",
            {**base, "message": f"Unknown card type “{cell.get('type')}”."},
            request=request,
        )
    user = request.user
    if not ct.may_show(user):
        return render_to_string("dashboards/cells/restricted.html", {**base, "label": cell_title(cell) or ct.label})
    metric = None
    if ct.needs_metric:
        metric = cell_source(cell)
        if metric is None:
            gone = "This card has no source."
            if cell.get("metric"):
                gone = f"Metric “{cell.get('metric')}” no longer exists."
            return render_to_string("dashboards/cells/error.html", {**base, "message": gone}, request=request)
        if not may_read(metric, user):
            return render_to_string(
                "dashboards/cells/restricted.html", {**base, "label": cell_title(cell) or metric.name}
            )
    period = cell_period(cell, period)
    # A slice another card sent this one (options.listen): checked against its
    # data, then AND-ed onto a copy of its source, so every number, group, bucket
    # and row it draws is narrowed alike; refused with a reason, never dropped.
    sliced = None
    if narrow:
        sliced, problem = listened_narrow(cell, narrow, metric)
        if problem:
            return render_to_string("dashboards/cells/error.html", {**base, "message": problem}, request=request)
        if metric is not None and sliced:
            metric = copy.copy(metric)
            metric.filter_tree = and_trees(metric.filter_tree, sliced)
    ctx = CellContext(
        request=request,
        dashboard=dashboard,
        metric=metric,
        period=period,
        rows_url=source_rows_url(dashboard, cell, metric, user),
        narrow=sliced,
    )
    try:
        context = ct.build(cell, ctx)
    except Exception:  # noqa: BLE001 — a component's bug must not take the page down
        logger.exception("dashboard %s cell %s failed", dashboard.slug, cell.get("id"))
        return render_to_string(
            "dashboards/cells/error.html", {**base, "message": "This card failed to render."}, request=request
        )
    html = render_to_string(ct.template, {**base, **context, "period": period}, request=request)
    more = more_link(cell)
    if more is not None:
        html += render_to_string("dashboards/cells/more_link.html", {"more": more})
    return html


def _groups(metric: Metric, cell: dict[str, Any], request: HttpRequest, period: Optional[str], *, other: bool) -> list:
    opts = cell.get("options") or {}
    return group_values(
        metric,
        request,
        str(opts.get("dimension") or ""),
        limit=int(opts.get("limit", 5) or 5),
        other=other,
        period=period,
    )


#: What a card its viewer can't read still shows of itself: where it sits and
#: what it is, as the page draws it (a "restricted" card with its title).
_RESTRICTED_KEYS = ("id", "type", "x", "y", "w", "h", "title", "metric", "dataset", "use_period")


def cell_unreadable(cell: Any, user: Any) -> bool:
    """Whether *user* may not read the data behind *cell* (its saved metric's
    or its own dataset's access tier, as the page judges it)."""
    if not isinstance(cell, dict):
        return False
    if cell.get("component") and not (cell.get("metric") or cell.get("dataset")):
        # A placement by saved card's key (as written, before the layout expands
        # it): judged by the saved card's own source (Y1-5).
        from .models import Component

        saved = Component.objects.filter(key=str(cell["component"])).first()
        return saved is not None and cell_unreadable(saved.as_cell(), user)
    source = cell_source(cell)
    return source is not None and not may_read(source, user)


def new_source_unreadable(cell: Any, user: Any) -> bool:
    """For a card being written (new, or given a new source): whether *user*
    may not read its data. A source in a scope they can't see isn't
    "unreadable" but missing: it is left to the write's validation, which
    refuses it word for word as a key that doesn't exist (the write is
    validated as *user*'s, :func:`apps.smallstack.scopes.writing_as`)."""
    with seen_by(user):
        return cell_unreadable(cell, user)


def definition_unreadable(obj: Any, user: Any) -> bool:
    """Whether *user* may not read the data behind *obj*: a Metric, a Component,
    or a dashboard cell. The one test every read surface uses (pages, REST,
    MCP) before showing a stored definition."""
    from .models import Component

    if isinstance(obj, Metric):
        return not may_read(obj, user)
    if isinstance(obj, Component):
        return cell_unreadable(obj.as_cell(), user)
    return cell_unreadable(obj, user)


def readable_definition(user: Any, obj: Any) -> Any:
    """*obj* as *user* may see its definition, for every read surface (X1-7 /
    Y1-4; the round's UPSTREAM item 1). A Metric they can't read gets
    ``definition_hidden`` (its ``filter_summary`` then reads as
    :data:`HIDDEN_READING`, and pages leave its filter JSON out); a dashboard
    cell or layout is stripped to placement, type, title and source name
    (:func:`readable_cell`); a serialised row (REST/MCP) loses ``filter_tree``
    (and a card's ``options``) and says ``restricted``. Never saved: a write
    keeps a definition its writer can't read as stored (:func:`guard_unreadable`)."""
    if isinstance(obj, Metric):
        if definition_unreadable(obj, user):
            obj.definition_hidden = True
        return obj
    if isinstance(obj, list):
        return readable_layout(obj, user)
    return readable_cell(obj, user)


def readable_row(user: Any, data: dict[str, Any], obj: Any) -> dict[str, Any]:
    """A REST/MCP row of *obj* (a Metric or Component) through the same rule."""
    if obj is not None and definition_unreadable(obj, user):
        data.pop("filter_tree", None)
        if not isinstance(obj, Metric):
            data.pop("options", None)
        data["restricted"] = True
    return data


def readable_cell(cell: Any, user: Any) -> Any:
    """*cell* as *user* may see its definition: whole when they can read its
    data; otherwise only its placement, type, title and source's name, plus
    ``restricted: true`` — never its filter values, options or design, which
    the page doesn't show them either (V3-3). For output only."""
    if not cell_unreadable(cell, user):
        return cell
    return {**{k: cell[k] for k in _RESTRICTED_KEYS if k in cell}, "restricted": True}


def readable_layout(layout: Any, user: Any) -> Any:
    """Every cell of *layout* through :func:`readable_cell` (the REST and MCP
    reads of a dashboard, and its list rows)."""
    if not isinstance(layout, list):
        return layout
    return [readable_cell(c, user) for c in layout]


_PLACEMENT_KEYS = ("x", "y", "w", "h")


def unreadable_problem(cell: dict[str, Any], what: Any = None) -> str:
    name = f"{cell.get('id')!r}" + (f" (“{cell['title']}”)" if cell.get("title") else "")
    changed = f" (you sent {', '.join(what)})" if what else ""
    return (
        f"card {name} draws data you can't open, so you can move, resize or remove it but not change it{changed}. "
        "Someone who can read its data can edit it."
    )


def guard_unreadable(stored: Any, incoming: Any, user: Any) -> tuple[Any, list[str]]:
    """A whole layout written by *user* (``update_dashboard``, a REST ``PATCH``
    of ``layout``, the page's Save), made safe for the cards whose data *user*
    can't read: those reads gave them only the card's place and name
    (``readable_cell``), so a layout written back from such a read would
    otherwise erase the card's filter without a word (W3-1). Each such card
    (matched by id) is written back exactly as stored, keeping only the place
    and size sent. Sending it changed in any other way — a different filter,
    type, title or options — is refused with a problem naming it; leaving it
    out removes it, as for any card. ``(layout, problems)``."""
    if not isinstance(incoming, list) or user is None:
        return incoming, []
    stored_list = stored if isinstance(stored, list) else []
    stored_cells = {c["id"]: c for c in stored_list if isinstance(c, dict) and c.get("id") is not None}
    hidden = {cell_id: c for cell_id, c in stored_cells.items() if cell_unreadable(c, user)}
    out: list[Any] = []
    problems: list[str] = []

    def bare(cell: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in cell.items() if k not in (*_PLACEMENT_KEYS, "restricted")}

    for cell in incoming:
        cell_id = cell_key(cell)
        if cell_id not in hidden:
            before = stored_cells.get(cell_id)
            changed_here = before is None or bare(before) != bare(cell)
            if isinstance(cell, dict) and changed_here and new_source_unreadable(cell, user):
                # A new or re-sourced card over data the writer can't read: refused,
                # as a metric over it is (X1-8).
                problems.append(source_problem(cell))
            out.append(cell)
            continue
        kept = hidden[cell_id]
        sent = bare(cell)
        shown = bare(readable_cell(kept, user))
        if sent not in (shown, bare(kept)):
            # Name what they changed of what they were shown (X1-6), unless they
            # sent keys only the full definition has.
            base = bare(kept) if set(sent) - set(shown) else shown
            changed = sorted(k for k in set(sent) | set(base) if sent.get(k) != base.get(k))
            problems.append(unreadable_problem(kept, changed))
        out.append({**kept, **{k: cell[k] for k in _PLACEMENT_KEYS if k in cell}})
    return out, problems


def source_problem(cell: dict[str, Any]) -> str:
    """Why a card over data *the writer* can't read is refused (X1-8), in a
    sentence: a placed saved card names the saved card (G2-4)."""
    if cell.get("component") and not (cell.get("metric") or cell.get("dataset")):
        return (
            f"the saved card {cell['component']!r} draws data you can't open, so you can't place it "
            "(someone who can read its data can)."
        )
    name = f"card {cell['id']!r}" if cell.get("id") else "the new card"
    return (
        f"{name} would draw data you can't open: pick a dataset or metric you can read "
        "(someone who can read it can add this card)."
    )


def cell_definition(cell: dict[str, Any]) -> dict[str, Any]:
    """What a cell *is*, as stored: placement, type, title, its options, and its
    source (a saved metric's key, or the dataset definition an inline card
    keeps); a saved card's key and name when it places one. The first half of a
    snapshot entry, so an agent can check a card's design without reading the
    whole layout (or scraping its HTML)."""
    entry: dict[str, Any] = {k: cell.get(k) for k in ("id", "type", "metric", "title", "x", "y", "w", "h")}
    if cell.get("about"):
        entry["about"] = cell["about"]
    entry["options"] = cell.get("options") or {}
    if cell.get("use_period") is False:
        entry["use_period"] = False
    if cell.get("component"):
        entry["component"] = cell["component"]
        entry["name"] = cell.get("name", "")
    if cell.get("dataset"):
        for key in SOURCE_KEYS:
            if key in cell:
                entry[key] = cell[key]
    return entry


def board_values(
    dashboard: Dashboard, request: HttpRequest, period: Optional[str], *, only: Optional[str] = None
) -> list[dict[str, Any]]:
    """Every cell (or the one whose id is *only*), defined and evaluated: its
    :func:`cell_definition` plus ``result`` (a one-number card), ``groups`` (a
    grouped card), ``goals``, ``markdown`` (a note), whatever its type's
    ``values`` hook gives (a chart's groups or series, a table's rows, a
    calendar's events), ``restricted`` or ``error``. What an agent reads to
    check the dashboard it built."""
    from .components import layout_problems

    out = []
    # A card stored before a rule tightened (V1-4) says what is wrong with it.
    # Asked for one card, check that card alone: checking every card on the
    # board to answer for one cost a 31-card board's per-card fetch ~3 s of
    # server time. Problems that only exist between cards (two overlapping)
    # belong to the whole board's read.
    checked = dashboard.layout
    if only is not None:
        checked = [c for c in dashboard.layout if isinstance(c, dict) and c.get("id") == only]
    broken = layout_problems(checked, owner_id=dashboard.owner_id)
    for cell in dashboard.layout:
        if not isinstance(cell, dict) or (only is not None and cell.get("id") != only):
            continue
        if cell_unreadable(cell, request.user):
            # Placement, type and title only, as the page shows it (V3-3).
            out.append(cell_definition(readable_cell(cell, request.user)) | {"restricted": True})
            continue
        entry = cell_definition(cell)
        if cell.get("id") in broken:
            entry["problems"] = broken[cell["id"]]
        ct = get_component_type(str(cell.get("type", "")))
        metric = cell_source(cell)
        if metric is not None and is_inline(metric):
            entry["dataset"] = metric.dataset
        when = cell_period(cell, period)
        if ct is None:
            entry["error"] = "unknown component type"
        elif not ct.may_show(request.user):
            entry["restricted"] = True
        elif ct.needs_metric and metric is None:
            entry["error"] = "metric no longer exists" if cell.get("metric") else "no source"
        elif metric is not None and (cell.get("type") == "metric" or ct.single_value):
            # Any one-number design (a gauge too) has its number to check.
            entry["result"] = evaluate(metric, request, period=when).as_dict()
            if entry["result"].get("problems") and "problems" not in entry:
                # Why it has no number, where every other card says it (X1-9).
                entry["problems"] = list(entry["result"]["problems"])
        elif metric is not None and cell.get("type") == "metric_group":
            if not may_read(metric, request.user):
                entry["restricted"] = True
            else:
                other = (cell.get("options") or {}).get("other", True) is not False
                try:
                    groups = _groups(metric, cell, request, when, other=other)
                    entry["groups"] = [
                        {k: g.get(k) for k in ("label", "value", "display", "state", "other")} for g in groups
                    ]
                except ValueError as exc:
                    entry["error"] = str(exc)
        elif cell.get("type") == "goals":
            from .goals import goal_values
            from .models import GoalList

            goal_list = GoalList.objects.filter(slug=(cell.get("options") or {}).get("goal_list") or "").first()
            if goal_list is None:
                entry["error"] = "goal list no longer exists"
            elif not goal_list.can_view(request.user):
                entry["restricted"] = True
            else:
                entry["goals"] = goal_values(goal_list, request, period=when or "")
        elif cell.get("type") == "text":
            entry["markdown"] = (cell.get("options") or {}).get("markdown", "")
        elif ct.values is not None:
            if metric is not None and not may_read(metric, request.user):
                entry["restricted"] = True
            else:
                ctx = CellContext(request=request, dashboard=dashboard, metric=metric, period=when)
                try:
                    entry.update(ct.values(cell, ctx))
                except Exception:  # noqa: BLE001 — one card's bug must not take the snapshot down
                    logger.exception("dashboard %s cell %s: values failed", dashboard.slug, cell.get("id"))
                    entry["error"] = "This card could not be evaluated."
        out.append(entry)
    return json.loads(json.dumps(out, default=str))


#: What one card's edit may change (``update_card``). Placement moves and
#: resizes it; the rest is its design, which a saved card's placement takes
#: from the saved card instead.
CARD_PLACEMENT_CHANGES = ("x", "y", "w", "h", "title", "about", "use_period")
CARD_CHANGES = (*CARD_PLACEMENT_CHANGES, "type", "metric", *SOURCE_KEYS, "options")
#: What adding one card takes (``add_card``): a saved card's key, or a card of its own.
CARD_ADD_KEYS = frozenset({*CARD_CHANGES, "component", "id"})


def update_card(dashboard: Dashboard, cell_id: str, changes: Any, user: Any = None) -> dict[str, Any]:
    """Edit one card in place: the keys in *changes* replace the card's own
    (``null`` removes one), ``options`` merges key by key (an option set to
    ``null`` is removed), and the result is validated as a whole layout write
    is — so a move onto another card, an option the type doesn't take or a bad
    source is refused with the same problems. Giving ``metric`` drops the card's
    own dataset source and giving ``dataset`` drops its metric. The layout is
    read fresh and written under a row lock, so the other cards are as stored
    now, never as some earlier read saw them. A page holding an older copy
    can't put them back either: its whole-layout save carries the layout's
    version and is refused (409) once this write has moved it on (V3-1).
    ``{ok, cell, url, version}`` or ``{error, problems?}``. The caller checks
    the person may edit the dashboard."""
    from django.core.exceptions import ValidationError
    from django.db import transaction

    if not isinstance(changes, dict) or not changes:
        return {"error": f"send at least one change: {', '.join(CARD_CHANGES)}"}
    unknown = sorted(k for k in changes if k not in CARD_CHANGES)
    if unknown:
        return {"error": f"a card has no {', '.join(map(repr, unknown))}; it takes {', '.join(CARD_CHANGES)}"}
    if changes.get("metric") not in (None, "") and changes.get("dataset") not in (None, ""):
        return {"error": "give metric (a saved metric) or dataset (the card's own source), not both"}
    options = changes.get("options")
    if isinstance(options, str):  # a JSON object sent as a string merges too (G5-4)
        try:
            options = json.loads(options)
        except ValueError:
            pass
        else:
            changes = {**changes, "options": options}
    if "options" in changes and options is not None and not isinstance(options, dict):
        return {"error": 'options must be a JSON object, e.g. {"limit": 8}; an option set to null is removed'}
    with transaction.atomic():
        fresh = Dashboard.objects.select_for_update().get(pk=dashboard.pk)
        layout = fresh.layout if isinstance(fresh.layout, list) else []
        index = next((i for i, c in enumerate(layout) if isinstance(c, dict) and c.get("id") == cell_id), None)
        if index is None:
            return {
                "error": f"no cell {cell_id!r} on this dashboard (the board's values, or dashboard_snapshot, list them)"
            }
        cell = copy.deepcopy(layout[index])
        if user is not None and cell_unreadable(cell, user):
            # Its definition is hidden from this person (readable_cell), so they
            # may move or resize it, never rewrite what it draws (W3-1).
            design = [k for k in changes if k not in _PLACEMENT_KEYS]
            if design:
                return {"error": unreadable_problem(cell, design)}
        if cell.get("component"):
            design = [k for k in changes if k not in CARD_PLACEMENT_CHANGES]
            if design:
                return {
                    "error": f"this card places the saved card {cell['component']!r}, so its "
                    f"{', '.join(design)} come from that card: edit it with update_component (every dashboard "
                    "placing it follows), or remove this card and add one of its own"
                }
        for key, value in changes.items():
            if key == "options":
                merged = {} if value is None else dict(cell.get("options") or {})
                for name, option in (value or {}).items():
                    if option is None:
                        merged.pop(name, None)
                    else:
                        merged[name] = option
                cell["options"] = merged
            elif value is None or (key in ("title", "about", "metric", "dataset") and value == ""):
                cell.pop(key, None)
            else:
                cell[key] = value
        if changes.get("metric") not in (None, ""):
            for key in SOURCE_KEYS:
                cell.pop(key, None)
        if changes.get("dataset") not in (None, ""):
            cell.pop("metric", None)
        resourced = any(k in changes for k in ("type", "metric", *SOURCE_KEYS))
        if user is not None and resourced and new_source_unreadable(cell, user):
            return {"error": source_problem(cell)}  # X1-8
        fresh.layout = [*layout[:index], cell, *layout[index + 1 :]]
        try:
            with writing_as(user) if user is not None else nullcontext():
                fresh.save()
        except ValidationError as exc:
            problems = exc.message_dict.get("layout", exc.messages) if hasattr(exc, "error_dict") else exc.messages
            return {
                "error": "the card was not changed",
                "problems": [str(p).replace(f"layout[{index}]", "card") for p in problems],
            }
    return {
        "ok": True,
        # As this person may see it: no definition of a card they can't read (W3-6).
        "cell": readable_cell(fresh.cell(cell_id), user) if user is not None else fresh.cell(cell_id),
        "url": fresh.get_absolute_url(),
        "version": layout_version(fresh.layout),
        **board_warnings(fresh, user),
    }


def layout_version(layout: Any) -> str:
    """A short fingerprint of a stored layout. The page sends the one it loaded
    with its whole-layout save; a different one now means someone (an agent, a
    second tab) changed the dashboard since, and the save is refused rather
    than silently putting their cards back (V3-1)."""
    import hashlib

    text = json.dumps(layout if isinstance(layout, list) else [], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def same_design(stored: dict[str, Any], posted: dict[str, Any]) -> bool:
    """Whether *posted* (the Edit card dialog's card) draws what *stored* does:
    the same type, source and options, blanks and defaults read alike."""

    def norm(value: Any) -> Any:
        return None if value in (None, "", {}, []) else value

    # The dialog never sends a publish its card can't send (it shows no field for
    # it): a stored one doesn't make a retitle a design change (G1-7). Nor do the
    # type's defaults the builder fills in for options the card doesn't set (G11-1).
    stored = drop_inert_publish(stored)
    stored = {**stored, "options": without_defaults(stored.get("type", ""), stored.get("options"))}
    posted = {**posted, "options": without_defaults(posted.get("type", ""), posted.get("options"))}

    keys = ("type", "metric", *SOURCE_KEYS, "options")
    if any(norm(stored.get(k)) != norm(posted.get(k)) for k in keys if k != "agg"):
        return False
    return (stored.get("agg") or "count") == (posted.get("agg") or "count") or not (
        stored.get("dataset") or posted.get("dataset")
    )


def card_version(cell: Any) -> str:
    """One card's fingerprint without its place and size: what the Edit card
    dialog opened on (W3-3). Moving a card meanwhile isn't a conflict."""
    unplaced = {k: v for k, v in cell.items() if k not in ("x", "y", "w", "h")} if isinstance(cell, dict) else cell
    return layout_version([unplaced])


def add_card(dashboard: Dashboard, args: dict[str, Any], user: Any) -> dict[str, Any]:
    """Append one card (MCP ``dashboard_add_card``, REST ``POST …/cells/``): a saved
    card by ``component`` key, or an inline one by ``type`` + its source and
    options; at ``x``/``y`` or after the last card. Validated as a layout write,
    under a row lock. ``{ok, cell, url, cells, version}`` or ``{error,
    problems?}``. The caller checks the person may edit the dashboard."""
    from django.core.exceptions import ValidationError
    from django.db import transaction

    from .components import next_position
    from .models import Component

    component = None
    if args.get("component"):
        component = Component.objects.filter(key=str(args["component"])).first()
        if component is None or not component.can_view(user):
            return {
                "error": f"no saved card {args.get('component')!r} "
                "(GET /smallstack/api/dashboards/components/, or list_components, lists them)"
            }
    if component is None and not args.get("type"):
        return {"error": "give component (a saved card's key) or type (list_dashboard_components lists them)"}
    ct = get_component_type(component.type if component else str(args.get("type") or ""))
    if ct is None:
        return {
            "error": f"unknown type {args.get('type')!r} "
            "(GET /smallstack/dashboards/api/components/, or list_dashboard_components, lists them)"
        }
    sizes: dict[str, Optional[int]] = {}
    for name in ("w", "h", "x", "y"):
        value = args.get(name)
        if value in (None, ""):
            sizes[name] = None
            continue
        whole = value.is_integer() if isinstance(value, float) else not isinstance(value, bool)
        try:
            sizes[name] = int(value) if whole else None
        except (TypeError, ValueError):
            sizes[name] = None
        if sizes[name] is None:  # int(1.5) is 1: a fraction was taken as its floor (REF26)
            return {"error": f"{name} must be a whole number, not {value!r}"}
        if sizes[name] is not None and (sizes[name] or 0) < (0 if name in ("x", "y") else 1):
            bounds = {"x": "0–11", "y": "0 or more", "w": "1–12", "h": "1–12"}[name]
            return {"error": "the card was not added", "problems": [f"card.{name}: {bounds}, not {value!r}"]}
    with transaction.atomic():
        fresh = Dashboard.objects.select_for_update().get(pk=dashboard.pk)
        layout = fresh.layout if isinstance(fresh.layout, list) else []
        w = sizes["w"] or ct.default_size[0]
        h = sizes["h"] or ct.default_size[1]
        x, y = next_position(layout, w)
        cell: dict[str, Any] = {
            "x": sizes["x"] if sizes["x"] is not None else x,
            "y": sizes["y"] if sizes["y"] is not None else y,
            "w": w,
            "h": h,
        }
        if component is not None:
            cell["component"] = component.key  # its type, metric and options come from the saved card
            placed_keys: tuple[str, ...] = ("title", "about", "id")
        else:
            cell["type"] = ct.key
            placed_keys = ("metric", *SOURCE_KEYS, "title", "about", "options", "id")
        for key in placed_keys:
            if args.get(key) not in (None, ""):
                cell[key] = args[key]
        if args.get("use_period") is False:
            cell["use_period"] = False
        if user is not None and new_source_unreadable(cell, user):
            return {"error": source_problem(cell)}  # X1-8
        before = {c.get("id") for c in layout if isinstance(c, dict)}
        fresh.layout = [*layout, cell]
        try:
            with writing_as(user) if user is not None else nullcontext():
                fresh.save()
        except ValidationError as exc:
            problems = exc.message_dict.get("layout", exc.messages) if hasattr(exc, "error_dict") else exc.messages
            # The new card is the last: name it as "card", not by a position the caller never sent.
            return {
                "error": "the card was not added",
                "problems": [str(p).replace(f"layout[{len(layout)}]", "card") for p in problems],
            }
    added = next(c for c in fresh.layout if c.get("id") not in before)
    return {
        "ok": True,
        "cell": readable_cell(added, user) if user is not None else added,
        "url": fresh.get_absolute_url(),
        "cells": len(fresh.layout),
        "version": layout_version(fresh.layout),
        **board_warnings(fresh, user),
    }


def remove_card(dashboard: Dashboard, cell_id: str) -> dict[str, Any]:
    """Remove one card by id (MCP ``dashboard_remove_card``, REST ``DELETE
    …/cells/<id>/``, the page's card menu), under a row lock: the other cards
    stay exactly as stored. ``{ok, cells, version}`` or ``{error}``."""
    from django.core.exceptions import ValidationError
    from django.db import transaction

    with transaction.atomic():
        fresh = Dashboard.objects.select_for_update().get(pk=dashboard.pk)
        layout = fresh.layout if isinstance(fresh.layout, list) else []
        if not any(isinstance(c, dict) and c.get("id") == cell_id for c in layout):
            return {"error": f"no cell {cell_id!r} on this dashboard"}
        fresh.layout = [c for c in layout if not (isinstance(c, dict) and c.get("id") == cell_id)]
        try:
            fresh.save()  # the other cards unchanged: a stale one is kept as stored (V1-4)
        except ValidationError as exc:
            problems = exc.message_dict.get("layout", exc.messages) if hasattr(exc, "error_dict") else exc.messages
            return {"error": "the card was not removed", "problems": problems}
    return {"ok": True, "cells": len(fresh.layout), "version": layout_version(fresh.layout)}


def board_attention(dashboard: Dashboard, request: HttpRequest, period: Optional[str]) -> dict[str, Any]:
    """Which metric cards need attention at *period*: ``{attention: [{name,
    state, display}], fine, rated, when}``. ``attention`` holds the cards (and
    grouped cards' groups) whose threshold state is danger or warning, worst
    first; ``fine`` counts the success ones; cards without colour rules
    aren't rated."""
    metrics = {m.key: m for m in Metric.objects.filter(key__in=dashboard.metric_keys())}
    attention: list[dict[str, Any]] = []
    fine = 0
    for cell in dashboard.layout:
        if not isinstance(cell, dict) or cell.get("type") not in ("metric", "metric_group"):
            continue
        metric = cell_source(cell, metrics=metrics)
        if metric is None or not may_read(metric, request.user):
            continue
        when = cell_period(cell, period)
        name = str(cell_title(cell) or metric.name)
        if cell["type"] == "metric":
            result = evaluate(metric, request, period=when)
            states = [(name, result.state, result.display)]
        else:
            try:
                groups = _groups(metric, cell, request, when, other=False)
            except (FilterTreeError, ValueError):
                continue
            states = [(f"{name}: {g['label']}", g.get("state"), g["display"]) for g in groups]
        for label, state, display in states:
            if state in ("danger", "warning"):
                attention.append({"name": label, "state": state, "display": display})
            elif state == "success":
                fine += 1
    attention.sort(key=lambda a: a["state"] != "danger")
    return {
        "attention": attention,
        "fine": fine,
        "rated": len(attention) + fine,
        "when": period_heading(period).lower(),
    }


def packed_rows(cells: Any) -> dict[str, int]:
    """``{cell id: row}``: where gridstack (``float: false``, dashboard.js) puts
    each card once it starts, packing every card up into the empty rows above
    it, in its own order (top row first, left to right; the first card to the
    top). The page's first paint (a CSS grid, before gridstack's deferred
    script) and an embed (no gridstack) place cards here, so a stored layout
    with a gap — a card removed from the card menu leaves the rest as stored —
    doesn't paint the gap and then jump (T1-1). The stored layout is unchanged."""

    def place(c: dict[str, Any]) -> tuple[int, int, int, int]:
        try:
            return int(c.get("x", 0)), int(c.get("y", 0)), max(int(c.get("w", 3)), 1), max(int(c.get("h", 2)), 1)
        except (TypeError, ValueError):
            return 0, 0, 3, 2

    # [x, y, w, h] per card, with its id; y is what packing changes.
    nodes: list[tuple[str, list[int]]] = [(str(c.get("id")), list(place(c))) for c in cells if isinstance(c, dict)]
    nodes.sort(key=lambda n: (n[1][1], n[1][0]))

    def collides(me: list[int], y: int) -> bool:
        x, _y, w, h = me
        return any(
            box is not me and x < box[0] + box[2] and box[0] < x + w and y < box[1] + box[3] and box[1] < y + h
            for _id, box in nodes
        )

    for i, (_id, box) in enumerate(nodes):
        while box[1] > 0:
            up = 0 if i == 0 else box[1] - 1
            if i != 0 and collides(box, up):
                break
            box[1] = up
    return {cell_id: box[1] for cell_id, box in nodes}


def card_abouts(layout: list[Any], user: Any) -> dict[str, str]:
    """What each card means, by its id, for its ⓘ: its own ``about``, else its
    saved card's description, else its metric's. Two queries for the layout;
    a card *user* can't read has none (its text could say what's in it)."""
    from .models import Component

    cells = [c for c in layout if isinstance(c, dict) and c.get("id")]
    card_keys = {c["component"] for c in cells if c.get("component")}
    metric_keys = {c["metric"] for c in cells if isinstance(c.get("metric"), str)}
    explained: dict[tuple[str, Any], str] = {
        **{
            ("component", k): d
            for k, d in Component.objects.filter(key__in=card_keys).values_list("key", "description")
        },
        **{("metric", k): d for k, d in Metric.objects.filter(key__in=metric_keys).values_list("key", "description")},
    }
    out = {}
    for c in cells:
        if cell_unreadable(c, user):
            continue
        text = (
            c.get("about")
            or explained.get(("component", c.get("component")))
            or explained.get(("metric", c.get("metric")))
        )
        if text:
            out[str(c["id"])] = str(text)
    return out


def board_embed(
    dashboard: Dashboard, request: HttpRequest, *, period: Optional[str] = None, lazy: bool = True
) -> dict[str, Any]:
    """*dashboard* laid out for embedding in any page: ``{dashboard, period,
    heading, refresh, cells: [{id, type, x, y, w, h, url, html}]}``, cells in
    reading order (top to bottom, left to right — how they stack on a phone).

    *period* defaults to the dashboard's own; ``""`` means all time. ``lazy`` cells carry ``url`` (the
    cell endpoint, which htmx loads); otherwise ``html`` is rendered now through
    :func:`render_cell` (no htmx needed — an email, a PDF, a test)."""
    period = (dashboard.default_period or None) if period is None else (period or None)
    cells = []
    from .components import widget_refused

    shown = [
        c
        for c in dashboard.layout
        if isinstance(c, dict) and not (dashboard.system_key and widget_refused(c, request.user))  # as the page (T5-9)
    ]
    rows = packed_rows(shown)  # no empty rows, as on the page (T1-1)
    abouts = card_abouts(shown, request.user)
    for cell in sorted(shown, key=lambda c: (rows.get(str(c.get("id")), 0), c.get("x", 0))):
        url = reverse("dashboards_cell", kwargs={"slug": dashboard.slug, "cell_id": cell["id"]})
        html: SafeString | None = None
        if not lazy:
            html = mark_safe(render_cell(dashboard, cell, request, period))  # noqa: S308 — rendered by our templates
        cells.append(
            {
                "id": cell["id"],
                "type": cell.get("type"),
                "x": int(cell.get("x", 0)),
                "y": rows.get(str(cell.get("id")), 0),
                "w": int(cell.get("w", 3)),
                "h": int(cell.get("h", 2)),
                "url": f"{url}?period={period or 'all'}",
                "html": html,
                "ends": cell_ends(cell, request.user),  # publish / listen: linked cards (cards.js)
                "about_text": abouts.get(str(cell["id"]), ""),  # the card's ⓘ
            }
        )
    return {
        "dashboard": dashboard,
        "period": period,
        "heading": period_heading(period),
        "refresh": dashboard.refresh_seconds or 0,
        "cells": cells,
    }


def set_picture(dashboard: Dashboard, image: UploadedFile, alt: str = "") -> dict[str, Any]:
    """Give *dashboard* a new picture — the REST picture route and the MCP
    tool both land here. Returns ``{"ok", "cover_image", "cover_alt"}`` or
    ``{"error", "problems"}``; the caller has already checked ``can_edit``.
    The replaced file is deleted after the commit (``signals.py``)."""
    form = DashboardPictureForm(data={"cover_alt": alt}, files={"cover_image": image}, instance=dashboard)
    if not form.is_valid():
        return {"error": "the picture was not saved", "problems": form.errors.get_json_data()}
    # Only the picture's columns: a settings or layout change made meanwhile stays (Q1-2).
    form.save(commit=False).save(update_fields=PICTURE_COLUMNS)
    return picture_payload(dashboard)


#: What setting or clearing a picture writes, and nothing else.
PICTURE_COLUMNS = ["cover_image", "cover_alt", "updated_at"]


def clear_picture(dashboard: Dashboard) -> dict[str, Any]:
    dashboard.cover_image = ""  # type: ignore[assignment]
    dashboard.cover_alt = ""
    dashboard.save(update_fields=PICTURE_COLUMNS)
    return picture_payload(dashboard)


# -- sharing a personal dashboard --------------------------------------------


def share_payload(dashboard: Dashboard) -> dict[str, Any]:
    """Who a dashboard is shared with, as the share dialog and the
    ``dashboard_share`` tool report it."""
    people = list(dashboard.shared_with.order_by("username")) if dashboard.pk else []
    return {
        "ok": True,
        "everyone": bool(dashboard.shared_with_everyone),
        "people": [{"username": u.get_username(), "name": u.get_full_name() or u.get_username()} for u in people],
        "audience": dashboard.audience(),
    }


def set_sharing(
    dashboard: Dashboard,
    *,
    actor: Any,
    everyone: Optional[bool] = None,
    add: Any = (),
    remove: Any = (),
) -> dict[str, Any]:
    """Share a personal dashboard, or stop: *everyone* (everyone who can sign
    in), *add* / *remove* people (users, pks or usernames). The owner keeps
    editing it; the people added get a notification with the link. An
    ownerless dashboard is everyone's already, so there's nothing to set."""
    from django.contrib.auth import get_user_model

    from apps.smallstack.scopes import may_see_scope

    if dashboard.owner_id is None:
        return {"error": "this dashboard is shared with everyone already (it has no owner)"}
    User = get_user_model()

    unknown: list[str] = []

    def allowed(user: Any) -> bool:
        # Sharing sends the dashboard's name: never to someone outside its scope.
        return may_see_scope(user, dashboard.scope)

    def people(raw: Any, *, adding: bool) -> list[Any]:
        found = []
        for item in raw or ():
            user: Any
            if isinstance(item, User):
                user = item
            else:
                lookup = {"pk": item} if isinstance(item, int) or str(item).isdigit() else {"username": str(item)}
                user = User.objects.filter(is_active=True, **lookup).first()
            if user is not None and (allowed(user) or not adding):
                found.append(user)
            elif not isinstance(item, User) and str(item) not in unknown:
                # Someone outside the dashboard's scope reads exactly as a name
                # nobody has: the answer doesn't confirm the account (T2-10).
                unknown.append(str(item))
        return [u for u in found if u.pk != dashboard.owner_id]

    if everyone is not None and bool(everyone) != dashboard.shared_with_everyone:
        dashboard.shared_with_everyone = bool(everyone)
        dashboard.save(update_fields=["shared_with_everyone", "updated_at"])
    added = [u for u in people(add, adding=True) if not dashboard.shared_with.filter(pk=u.pk).exists()]
    if added:
        dashboard.shared_with.add(*added)
        _notify_shared(dashboard, added, actor)
    gone = people(remove, adding=False)
    if gone:
        dashboard.shared_with.remove(*gone)
    out = {**share_payload(dashboard), "added": [u.get_username() for u in added]}
    if unknown:
        out["unknown"] = sorted(unknown)
    # Shared "so she can look at it", a person may still read none of it: the
    # data is staff-only, or a metric is the owner's own. Say so now, rather
    # than leave the viewer to find dashes.
    blind = {u.get_username(): names for u in added if (names := unreadable_cards(dashboard, u))}
    if blind:
        out["cant_read"] = blind
        out["warning"] = "; ".join(
            f"{who} can't read {len(names)} of the cards ({', '.join(names)}): they show as restricted"
            for who, names in blind.items()
        )
    return out


def unreadable_cards(dashboard: Dashboard, user: Any) -> list[str]:
    """The titles of *dashboard*'s cards *user* won't see a number on: a
    dataset beyond their access (what ``evaluate`` marks restricted), or the
    owner's own hand-entered metric, whose entries only its owner reads."""
    names = []
    for cell in dashboard.layout or []:
        metric = cell_source(cell)
        if metric is None:
            continue
        if not may_read(metric, user):
            names.append(str(cell_title(cell) or metric.name))
    return names


def _notify_shared(dashboard: Dashboard, users: list[Any], actor: Any) -> None:
    """A bell for each person just given the dashboard, the first time only:
    removing and adding someone again sent the sender's text again, with no
    limit. Best-effort."""
    try:
        from apps.notifications.models import Notification
        from apps.notifications.services import notify

        told = set(
            Notification.objects.filter(
                kind="dashboards.shared", subject_key=f"dashboard:{dashboard.slug}", recipient__in=users
            ).values_list("recipient_id", flat=True)
        )
        users = [u for u in users if u.pk not in told]
        if not users:
            return

        who = actor.get_full_name() or actor.get_username() if actor is not None else "Someone"
        notify(
            users,
            title=f"{who} shared a dashboard with you: {dashboard.name}",
            message=dashboard.description or "Open it from Dashboards, under Shared with you.",
            url=dashboard.get_absolute_url(),
            kind="dashboards.shared",
            actor=actor,
            subject_key=f"dashboard:{dashboard.slug}",
        )
    except Exception:  # noqa: BLE001 — a bell is a courtesy, never a reason sharing fails
        logger.exception("dashboards: share notification failed for %s", dashboard.slug)


def picture_payload(dashboard: Dashboard) -> dict[str, Any]:
    return {
        "ok": True,
        "cover_image": dashboard.cover_image.url if dashboard.cover_image else None,
        "cover_alt": dashboard.cover_alt,
    }


# -- system dashboards: a page built on a dashboard row ---------------------------------


def system_dashboard(key: str, *, name: str, description: str = "") -> Dashboard:
    """The shared dashboard a page is built on (``Dashboard.system_key``),
    created on first use and kept in step with the published widgets.

    ``/smallstack/`` is ``system_dashboard(ADMIN_HOME_KEY, …)``; a downstream
    page can pin its own key the same way and get the editable grid, the
    period bar and the widget cards for free."""
    from django.core.exceptions import ValidationError
    from django.db import IntegrityError, transaction
    from django.utils.text import slugify

    dashboard = Dashboard.objects.filter(system_key=key).first()
    if dashboard is None:
        slug = base = slugify(key)[:70] or "system"
        n = 2
        while Dashboard.objects.filter(slug=slug).exists():
            slug = f"{base}-{n}"
            n += 1
        try:
            with transaction.atomic():
                dashboard = Dashboard(name=name, slug=slug, description=description, system_key=key)
                dashboard.save()
        except (IntegrityError, ValidationError):
            # Created by a concurrent first request. save() validates first, so the
            # unique system_key (or the slug both picked) usually arrives as a
            # ValidationError, not the database's IntegrityError (G10-1): read
            # the winner's row; anything else is a real problem.
            found = Dashboard.objects.filter(system_key=key).first()
            if found is None:
                raise
            dashboard = found
    sync_widgets(dashboard)
    return dashboard


def publishable_widgets() -> list[tuple[str, Any]]:
    """``[(key, widget)]`` for every widget an app publishes to dashboards
    (``on_dashboard=True``), in the widgets' own ``order``."""
    from .components import available_widgets

    found = [(key, widget) for key, widget, _info in available_widgets() if getattr(widget, "on_dashboard", True)]
    return sorted(found, key=lambda kw: getattr(kw[1], "order", 50))


def sync_widgets(dashboard: Dashboard) -> list[str]:
    """Place each newly published widget on *dashboard*; drop cards whose
    widget is gone. Returns the keys added.

    A widget is placed once: its key goes into ``offered_widgets``, so a card
    someone removes stays removed (Add card → Widget brings it back). A card
    whose widget is no longer registered — its app was disabled — leaves the
    layout and ``offered_widgets`` both, so it returns if the app does. New
    cards fill rows left to right below the existing ones, sized by the
    widget's ``default_size``, else its ``span`` (3 columns each, the old
    four-across grid) by 2 rows."""
    from django.db import transaction

    from apps.smallstack.displays import widget_size

    from .components import available_widgets

    registered = {key for key, _w, _i in available_widgets()}
    if not _widgets_out_of_step(dashboard, registered):
        return []  # the common case: one read, no lock
    with transaction.atomic():
        board = Dashboard.objects.select_for_update().get(pk=dashboard.pk)
        offered = [k for k in board.offered_widgets if isinstance(k, str) and k in registered]
        layout = [
            c
            for c in board.layout
            if not (c.get("type") == "widget" and (c.get("options") or {}).get("widget") not in registered)
        ]
        placed = {(c.get("options") or {}).get("widget") for c in layout if c.get("type") == "widget"}
        # A widget someone already put on the board by hand counts as offered:
        # mark it, don't place a second copy (T5-3).
        offered += [k for k, _w in publishable_widgets() if k in placed and k not in offered]
        fresh = [(k, w) for k, w in publishable_widgets() if k not in offered]
        if not fresh and layout == board.layout and offered == board.offered_widgets:
            return []
        bottom = max((int(c.get("y") or 0) + int(c.get("h") or 1) for c in layout), default=0)
        x, y, row_h = 0, bottom, 0
        for key, widget in fresh:
            w, h = widget_size(widget)
            if x + w > 12:
                x, y, row_h = 0, y + row_h, 0
            layout.append({"type": "widget", "x": x, "y": y, "w": w, "h": h, "options": {"widget": key}})
            x, row_h = x + w, max(row_h, h)
            offered.append(key)
        board.layout = layout
        board.offered_widgets = offered
        board.save()
    dashboard.refresh_from_db()
    return [k for k, _w in fresh]


def _widgets_out_of_step(dashboard: Dashboard, registered: set[str]) -> bool:
    offered = set(dashboard.offered_widgets)
    if any(k not in offered for k, _w in publishable_widgets()):
        return True
    if any(k not in registered for k in offered):
        return True
    return any(
        c.get("type") == "widget" and (c.get("options") or {}).get("widget") not in registered for c in dashboard.layout
    )


# -- the cards on a dashboard, as a table (the settings page) ---------------------------

#: What the cards table sorts by. ``value`` evaluates every card, only when asked.
CARD_SORTS = ("name", "design", "metric", "size", "value")


def cell_value(dashboard: Dashboard, cell: dict[str, Any], request: HttpRequest) -> dict[str, Any]:
    """One card's headline as a short value, at the dashboard's own period:
    ``{display, unit, state, number, note, problem, restricted}``. A metric
    card's number (a grouped card's total), a widget's headline, a goals
    card's "6 of 8 on target"; a note or an app's card with no one number has
    neither. Never raises, and never shows a user what they may not read."""
    from .components import available_widgets, card_style, styled_value, widget_number
    from .metrics import _is_number

    out: dict[str, Any] = {
        "display": "",
        "unit": "",
        "state": None,
        "number": None,
        "note": "",
        "problem": "",
        "restricted": False,
    }
    ct = get_component_type(str(cell.get("type", "")))
    user = request.user
    if ct is None:
        out["problem"] = "Unknown card type"
        return out
    if not ct.may_show(user):
        out["restricted"] = True
        return out
    try:
        if ct.needs_metric:
            metric = cell_source(cell)
            if metric is None:
                out["problem"] = "Its metric no longer exists" if cell.get("metric") else "It has no source"
            elif not may_read(metric, user):
                out["restricted"] = True
            else:
                result = evaluate(metric, request, period=cell_period(cell, dashboard.default_period or None))
                if not result.ok:
                    out["problem"] = result.error or "Can't evaluate"
                else:
                    shown = styled_value(result.value, metric, card_style(cell), result.state)
                    out.update(display=shown["display"], unit=shown["unit"], state=shown["state"])
                    out["number"] = float(result.value) if _is_number(result.value) else None
                    out["note"] = "total" if ct.key == "metric_group" else ""
        elif ct.key == "goals":
            from .goals import evaluate_goals
            from .models import GoalList

            goal_list = GoalList.objects.filter(slug=(cell.get("options") or {}).get("goal_list") or "").first()
            if goal_list is None:
                out["problem"] = "Its goal list no longer exists"
            elif not goal_list.can_view(user):
                out["restricted"] = True
            else:
                summary = evaluate_goals(
                    goal_list, request, period=cell_period(cell, dashboard.default_period or None), compare=False
                )["summary"]
                out["display"], out["number"] = summary["headline"], summary["pct"]
        elif ct.key == "widget":
            key = (cell.get("options") or {}).get("widget")
            found = next(((w, i) for k, w, i in available_widgets() if k == key), None)
            if found is None:
                out["problem"] = "This widget is no longer published"
            else:
                widget, info = found
                from apps.smallstack.displays import widget_data

                data = widget_data(widget, user, info.model_class if info is not None else None)
                out["display"], out["number"] = str(data.get("headline") or ""), widget_number(data)
    except Exception:  # noqa: BLE001 — one card's failure must not take the table down
        logger.exception("dashboard %s card %s: value failed", dashboard.slug, cell.get("id"))
        out["problem"] = "Can't evaluate"
    return out


def board_cards(dashboard: Dashboard, request: HttpRequest, order: str = "") -> dict[str, Any]:
    """The cards as table rows, in reading order unless *order* says otherwise:
    ``{rows: [{id, name, design, icon, metric, metric_url, size, value_url,
    value}], order, links, heading}``. *order* is one of :data:`CARD_SORTS`,
    ``-`` to flip. ``value`` is filled in only when sorting by it; otherwise
    each row loads its own from ``value_url``. Sorting only changes this
    table: a card's place on the dashboard comes from its grid position."""
    cells = sorted((c for c in dashboard.layout if isinstance(c, dict)), key=lambda c: (c.get("y", 0), c.get("x", 0)))
    keys = {c["metric"] for c in cells if isinstance(c.get("metric"), str)}
    metrics = {m.key: m for m in Metric.objects.filter(key__in=keys)}
    rows: list[dict[str, Any]] = []
    for cell in cells:
        ct = get_component_type(str(cell.get("type", "")))
        metric = metrics.get(str(cell.get("metric") or ""))
        name = cell_title(cell) or (metric.name if metric else "") or (ct.label if ct else str(cell.get("type")))
        own = inline_source(cell) if metric is None else None
        rows.append(
            {
                "id": cell.get("id"),
                "cell": cell,
                "name": name,
                "design": str(ct.label) if ct else str(cell.get("type")),
                "icon": ct.icon if ct else "",
                "metric": metric.name if metric else "",
                "metric_key": str(cell.get("metric") or ""),
                "metric_url": metric.get_absolute_url() if metric else "",
                # A card with a source of its own: the dataset it filters, in a word.
                "dataset": own.dataset if own is not None else "",
                "needs_metric": bool(ct and ct.needs_metric),
                "size": f"{cell.get('w', 1)} × {cell.get('h', 1)}",
                "area": int(cell.get("w", 1)) * int(cell.get("h", 1)),
                "value_url": reverse(
                    "dashboards_board_card_value", kwargs={"slug": dashboard.slug, "cell_id": cell.get("id")}
                ),
                "value": None,
            }
        )
    raw = str(order or "").strip()
    valid = raw if raw.lstrip("-") in CARD_SORTS else ""
    desc, key = valid.startswith("-"), valid.lstrip("-")
    if key == "value":
        for row in rows:
            row["value"] = cell_value(dashboard, row["cell"], request)
        have = [r for r in rows if r["value"]["number"] is not None]
        rest = [r for r in rows if r["value"]["number"] is None]
        have.sort(key=lambda r: r["value"]["number"], reverse=desc)
        rows = have + rest
    elif key == "size":
        rows.sort(key=lambda r: r["area"], reverse=desc)
    elif key:
        rows.sort(key=lambda r: str(r[key]).lower(), reverse=desc)
    base = reverse("dashboards_board_cards", kwargs={"slug": dashboard.slug})
    links = {}
    for sort_key in CARD_SORTS:
        if valid == sort_key:
            nxt, aria = f"-{sort_key}", "ascending"
        elif valid == f"-{sort_key}":
            nxt, aria = sort_key, "descending"
        else:
            nxt, aria = (f"-{sort_key}" if sort_key in ("size", "value") else sort_key), "none"
        links[sort_key] = {"url": f"{base}?order={nxt}", "aria_sort": aria}
    return {
        "rows": rows,
        "order": valid,
        "links": links,
        "base_url": base,
        "heading": period_heading(dashboard.default_period or None).lower(),
    }


# -- a card of its own: unlinking a placed saved card, copying a card's metric --------

#: What a copy of a metric carries over: everything that defines the number, and
#: the labels. Not the key (made from the new name), the owner or the dates.
METRIC_COPIED = (
    "description",
    "source",
    "dataset",
    "numerator",
    "denominator",
    "filter_tree",
    "agg",
    "measure",
    "period_field",
    "format",
    "unit",
    "thresholds",
    "empty_as_no_data",
    "tags",
)


def placement_counts(keys: set[str]) -> dict[str, int]:
    """How many dashboards show each saved card in *keys*. A dashboard that
    places one twice counts once: the question is "who else changes with it"."""
    counts: dict[str, int] = {}
    if not keys:
        return counts
    for layout in Dashboard.objects.values_list("layout", flat=True):
        placed = {str(c["component"]) for c in layout or [] if isinstance(c, dict) and c.get("component")}
        for key in placed & keys:
            counts[key] = counts.get(key, 0) + 1
    return counts


def copyable_metric(key: Any, user: Any) -> Optional[Metric]:
    """The metric a card could be given its own copy of: one *user* may see,
    and not one entered by hand, whose values are typed against that metric
    and wouldn't come along."""
    metric = Metric.objects.filter(key=key).first() if isinstance(key, str) and key else None
    if metric is None or metric.is_manual or not metric.can_view(user):
        return None
    return metric


def make_card_unique(dashboard: Dashboard, cell_id: str, user: Any, *, copy_metric: bool = False) -> dict[str, str]:
    """Make one card this dashboard's own, where it sits.

    A cell that places a saved card stops following it: it keeps the design it
    was showing (the cell already carries a copy) under the card's name, and
    the saved card and every other dashboard are left as they were. With
    *copy_metric* the card's metric is copied too (``"<name> (<dashboard>)"``,
    owned like the dashboard) and the card draws the copy, so its filter can
    change here alone. That part also suits a card that was never a saved one,
    on a duplicated dashboard still sharing its metrics with the original.

    Its place, size and options don't change. Returns ``{"metric": key}`` (the
    new metric's key, or ""). Raises ``LookupError`` for a card that isn't
    there, and ``ValidationError`` when the layout or the metric won't save;
    nothing is kept then."""
    from django.db import transaction

    created: Optional[Metric] = None
    with transaction.atomic():
        # The row as stored now, locked to the write: the copy writes only the
        # layout, with only this card changed (Q1-3: a stale whole-row save undid a
        # layout or settings change made meanwhile).
        dashboard = Dashboard.objects.select_for_update().get(pk=dashboard.pk)
        cell = dashboard.cell(cell_id)
        if cell is None:
            raise LookupError(cell_id)
        fresh = copy.deepcopy(cell)
        if fresh.pop("component", None):
            name = fresh.pop("name", "")
            if name and not fresh.get("title"):
                fresh["title"] = name
        original = copyable_metric(fresh.get("metric"), user) if copy_metric else None
        if original is not None:
            name = f"{original.name} ({dashboard.name})"[:120]
            created = Metric(
                key=metric_key_from_name(name),
                name=name,
                owner_id=dashboard.owner_id,
                created_by=user,
                **{field: copy.deepcopy(getattr(original, field)) for field in METRIC_COPIED},
            )
            created.save()
            fresh["metric"] = created.key
        dashboard.layout = [fresh if c.get("id") == cell_id else c for c in dashboard.layout]
        dashboard.save(update_fields=["layout", "updated_at"])
    return {"metric": created.key if created is not None else ""}


def readable_ids(dashboard: Dashboard, user: Any) -> set[str]:
    """The ids of the cards *user* sees on *dashboard* and may read: the ones
    a warning may name (T2-7)."""
    return {str(c.get("id")) for c in visible_layout(dashboard, user) if not cell_unreadable(c, user)}


def board_warnings(dashboard: Dashboard, user: Any = None) -> dict[str, Any]:
    """``{"warnings": [...]}`` (or ``{}``): the dashboard's one-ended channels
    (``components.link_warnings``) and listeners whose data can't take what
    they're sent (``components.mismatch_warnings``), naming only cards *user* may read — a
    card whose definition is hidden from them is still an end, never named
    (T2-7). Without *user* (an in-process caller), every card is named."""
    shown = readable_ids(dashboard, user) if user is not None else None
    # ...and a listener whose data has no column for what it's sent (T2-10).
    found = link_warnings(dashboard.layout, shown=shown) + mismatch_warnings(dashboard.layout, shown=shown)
    return {"warnings": found} if found else {}


def board_links(dashboard: Dashboard, user: Any = None) -> dict[str, Any]:
    """``{"links": [...]}`` (or ``{}``): how the dashboard's cards are linked,
    one entry per channel — ``{"channel", "senders": [{"id", "name",
    "column", "also"?}], "listeners": [{"id", "name", "map"?}]}``
    (``components.channel_directory``). What the arranging page's Links panel
    lists, and what an agent reads back to check its wiring. Only cards *user*
    may read are listed (T2-7)."""
    from .components import card_name, channel_directory

    cells = visible_layout(dashboard, user) if user is not None else list(dashboard.layout or [])
    readable = [c for c in cells if isinstance(c, dict) and (user is None or not cell_unreadable(c, user))]
    found = channel_directory((card_name(c), c, True) for c in readable)
    for channel in found:
        for row in (*channel["senders"], *channel["listeners"]):
            row.pop("here", None)
    return {"links": found} if found else {}


def cell_ends(cell: dict[str, Any], user: Any) -> dict[str, str]:
    """What the page writes on a card for cards.js: the channel its clicks
    are sent to (only for a type that can send, ``sent_channel``) and the one
    it listens to — neither for a card whose data *user* can't read, which
    draws nothing to click and whose options stay hidden (T2-6, T2-7)."""
    if cell_unreadable(cell, user):
        return {"publish": "", "listen": ""}
    return {"publish": sent_channel(cell), "listen": heard_channel(cell)}


def visible_layout(dashboard: Dashboard, user: Any) -> list[dict[str, Any]]:
    """The layout as ``user`` sees it: on a system board, without the widget
    cards their ``visible_to`` refuses (T5-9)."""
    from .components import widget_refused

    cells = [c for c in dashboard.layout if isinstance(c, dict)]
    if not dashboard.system_key:
        return cells
    return [c for c in cells if not widget_refused(c, user)]


def keep_hidden_cells(dashboard: Dashboard, posted: list[Any], user: Any) -> list[Any]:
    """An editor who can't see some cards of a system board saves the layout
    they saw: keep the cards hidden from them as stored, and move any whose
    slot the new layout now covers below everything (G3-1). An editor who sees
    every card gets exactly what they posted."""
    from .components import widget_refused

    if not dashboard.system_key:
        return posted
    hidden = [c for c in dashboard.layout if isinstance(c, dict) and widget_refused(c, user)]
    if not hidden:
        return posted
    hidden_ids = {c.get("id") for c in hidden}
    cells = [c for c in posted if cell_key(c) not in hidden_ids or cell_key(c) is None]

    def box(c: Any) -> tuple[int, int, int, int]:
        return int(c.get("x") or 0), int(c.get("y") or 0), int(c.get("w") or 1), int(c.get("h") or 1)

    def overlaps(a: Any, b: Any) -> bool:
        ax, ay, aw, ah = box(a)
        bx, by, bw, bh = box(b)
        return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah

    # The editor's grid had no slot for the hidden cards, so the cards below
    # them floated up. Put the hidden ones back where they were and push the
    # visible cards they now overlap down again (G5-2), column by column, as
    # the grid would have; only if that still collides is a hidden card moved
    # to the bottom.
    posted_cells = [dict(c) for c in cells if isinstance(c, dict)]
    for cell in sorted(hidden, key=lambda c: box(c)[1]):
        hx, hy, hw, hh = box(cell)
        for c in posted_cells:
            cx, cy, cw, _ch = box(c)
            if cx < hx + hw and hx < cx + cw and cy + _ch > hy:
                c["y"] = cy + hh
    placed: list[dict[str, Any]] = list(posted_cells)
    for cell in hidden:
        if any(overlaps(cell, c) for c in placed):
            bottom = max((box(c)[1] + box(c)[3] for c in placed), default=0)
            cell = {**cell, "x": 0, "y": bottom}
        placed.append(cell)
    if any(overlaps(a_, b_) for i, a_ in enumerate(placed) for b_ in placed[i + 1:]):
        # The push created a collision between visible cards: fall back to
        # the posted layout with the hidden cards below it.
        bottom = max((box(c)[1] + box(c)[3] for c in cells if isinstance(c, dict)), default=0)
        return list(cells) + [{**c, "x": 0, "y": bottom + 2 * i} for i, c in enumerate(hidden)]
    return placed
