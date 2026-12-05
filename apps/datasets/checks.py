"""System checks for datasets.

``datasets.W001``: a ``@dataset`` over a model whose CRUDView gates on more
than login or staff (``required_permission``, a ``PermissionRequiredMixin``,
or a mixin of its own), with no gate of its own. A dataset doesn't go through
the view, so the rows the view refuses are readable here by anyone the
dataset's ``access`` admits: on browse, REST, MCP, metrics, dashboards,
reports and calendars. Same failure shape as ``smallstack.W003``: the author
gates the view, sees it refuse, and has no reason to look at the dataset.
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.checks import Warning as CheckWarning
from django.core.checks import register

logger = logging.getLogger(__name__)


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
