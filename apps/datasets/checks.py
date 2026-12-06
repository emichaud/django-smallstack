"""System checks for datasets.

``datasets.W001``: a ``@dataset`` over a model whose CRUDView gates on more
than login or staff (``required_permission``, a ``PermissionRequiredMixin``,
or a mixin of its own), with no gate of its own. A dataset doesn't go through
the view, so the rows the view refuses are readable here by anyone the
dataset's ``access`` admits: on browse, REST, MCP, metrics, dashboards,
reports and calendars. Same failure shape as ``smallstack.W003``: the author
gates the view, sees it refuse, and has no reason to look at the dataset.

``datasets.W002``: a column declared with a type outside the vocabulary
(``("team_name", "str")``). Nothing refuses it, and every type-driven rule
quietly misreads it: the operators offered, value coercion, and the explicit
lookups (``<col>__icontains``, ``<col>__gte``), which are then unknown keys,
ignored, so the filter narrows nothing and returns every row.
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.checks import Warning as CheckWarning
from django.core.checks import register

logger = logging.getLogger(__name__)

#: The column types every type-driven rule knows: what a model field resolves
#: to (``apps.smallstack.api._model_field_type``), so a declared type matches.
COLUMN_TYPES = ("string", "integer", "float", "decimal", "boolean", "date", "datetime", "time", "fk")

#: Spellings people reach for, and the type they meant.
_NEAR_MISSES = {
    "str": "string",
    "text": "string",
    "char": "string",
    "int": "integer",
    "number": "integer",
    "bool": "boolean",
    "double": "float",
    "money": "decimal",
    "timestamp": "datetime",
    "foreignkey": "fk",
}


@register()
def check_datasets_repeat_the_view_gate(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """Warn for each dataset over a gated model that neither repeats the gate
    (``required_permission=``) nor says it is wider on purpose
    (``wider_than_view=True``)."""
    from apps.smallstack.checks import _crud_views

    from .core import get_dataset
    from .registry import all_defs

    gated: dict[Any, list[str]] = {}
    for view in _crud_views():
        try:
            if view.narrows_access():
                gated.setdefault(view._model(), []).append(f"{view.__module__}.{view.__qualname__}")
        except Exception:  # noqa: BLE001 — a broken view is another check's business
            logger.debug("datasets.W001: couldn't inspect %r", view, exc_info=True)

    out: list[CheckWarning] = []
    if not gated:
        return out
    for dfn in sorted(all_defs(), key=lambda d: d.key):
        if dfn.required_permission is not None or dfn.wider_than_view:
            continue
        try:
            ds = get_dataset(dfn.key)
            model = ds.model if ds is not None else None
        except Exception:  # noqa: BLE001 — a dataset that can't resolve is refused at runtime anyway
            continue
        views = gated.get(model) if model is not None else None
        if model is None or not views:
            continue
        out.append(
            CheckWarning(
                f"Dataset {dfn.key!r} reads {model._meta.label} with no required_permission, but "
                f"{', '.join(sorted(views))} gates that model on more than login or staff. Every dataset "
                "surface (browse, REST, MCP, metrics, dashboards, reports, calendars) serves its rows to "
                f"anyone its access={dfn.access!r} admits.",
                hint=(
                    'Repeat the view\'s gate on the dataset: @dataset(..., required_permission="<app>.<codename>"). '
                    "If the dataset is meant to be wider (a total over rows the view restricts), say so with "
                    "wider_than_view=True."
                ),
                obj=dfn.key,
                id="datasets.W001",
            )
        )
    return out


@register()
def check_dataset_column_types(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """Warn for each declared column type outside :data:`COLUMN_TYPES`."""
    from .registry import all_defs

    out: list[CheckWarning] = []
    for dfn in sorted(all_defs(), key=lambda d: d.key):
        for col in dfn.columns or []:
            if not isinstance(col, (tuple, list)) or len(col) < 2:
                continue  # a bare name: typed from the model
            name, typ = col[0], col[1]
            if typ in COLUMN_TYPES:
                continue
            meant = _NEAR_MISSES.get(str(typ).strip().lower())
            out.append(
                CheckWarning(
                    f"Dataset {dfn.key!r} declares column {name!r} as {typ!r}, which isn't a column type. It is "
                    "read as text with no type rules: a filter on it may narrow nothing (an explicit lookup "
                    "such as <col>__icontains or <col>__gte is ignored, returning every row).",
                    hint=(f"Did you mean {meant!r}? " if meant else "")
                    + f"Use one of {', '.join(COLUMN_TYPES)}, or leave the type out to read it from the model.",
                    obj=dfn.key,
                    id="datasets.W002",
                )
            )
    return out
