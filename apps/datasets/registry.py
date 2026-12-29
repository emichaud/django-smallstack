"""Dataset registry — the canonical list of ``@dataset`` queryset providers.

A dataset is a named function returning a Django ``QuerySet``. The decorator
registers it here; the registry then drives the picker list (``list_datasets``),
the REST surface, and the opt-in MCP tools. This mirrors ``apps/search/registry``
(first-wins keying + an ``add_register_hook`` seam so datasets declared from a
later app's ``ready()`` still self-expose to MCP, independent of INSTALLED_APPS
ordering).

Only stdlib is imported at module load — no Django models — so importing this
during app-package init is safe.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Optional, Protocol

if TYPE_CHECKING:
    from apps.smallstack.model_permissions import PermissionGate

logger = logging.getLogger(__name__)

# key -> DatasetDef. First-wins (see register()).
_dataset_registry: dict[str, "DatasetDef"] = {}

# Callbacks fired with each DatasetDef as it registers. Lets order-sensitive
# consumers (the MCP tool factory) react to *late* registrations from another
# app's ready(), instead of only seeing the datasets present at that instant.
_on_register_hooks: list = []


@dataclass
class DatasetDef:
    """A registered dataset: a queryset provider plus its exposure config."""

    key: str
    fn: Callable[..., Any]
    label: str = ""
    description: str = ""
    # Optional explicit columns. Each entry is a field name, or a
    # ``(name, type)`` tuple for a computed/annotated column whose type the
    # model helpers can't infer. None => derive from the queryset's model.
    columns: Optional[list] = None
    # Optional explicit filterable column names (which columns MAY be filtered).
    # None => all columns. This is the *declaration* side; the *runtime* active
    # filter values are the ``filters=`` arg on rows()/series()/scalar().
    filterable: Optional[list] = None
    # Optional declared *ratio* measures, computed in-DB as
    # ``sum(numerator) / sum(denominator)`` per group (never the average of
    # per-row ratios). Each entry: ``(name, numerator, denominator, fmt)`` where
    # ``fmt`` is ``"percent"`` (×100) or ``"ratio"``, plus an optional fifth
    # ``decimals`` (0-6; default 2) its values round to: a batting average is
    # 3 places. Empty denominator → None.
    measures: Optional[list] = None
    enable_api: bool = False
    enable_mcp: bool = False
    # MCP access tier for the generated tool. Secure default: staff-only.
    mcp_access: str = "staff"
    # Who may read this dataset through in-app surfaces that evaluate it on a
    # user's behalf — metrics, dashboards and reports (apps.dashboards).
    # ``"staff"`` (secure default) or ``"auth"`` (any signed-in user; the
    # dataset fn still receives the request for per-user scoping).
    access: str = "staff"
    # Where a row's object can be viewed. ``None`` (default) resolves
    # generically — the model's CRUDView detail route, else its
    # ``get_absolute_url()``; a callable ``(obj) -> str | None`` or a URL route
    # name (reversed with ``pk=``) overrides that; ``False`` opts out. The
    # resolved URL rides on every row as the ``url`` key (see Dataset.link_for).
    link: Any = None
    # Optional semantic units by column name (``{"talk_seconds": "seconds",
    # "fee": "currency"}``), surfaced as each schema column's ``unit`` so a
    # builder offers unit-appropriate formats. Undeclared columns fall back to
    # a name heuristic (``*_seconds`` → seconds, ``*_minutes`` → minutes).
    units: Optional[dict] = None
    # Number columns that are categories, not quantities (a pod, store or
    # floor number, a fiscal year): their schema ``role`` is ``"dimension"``,
    # so builders offer them to group by, while their type stays a number and
    # number filters (``pod__gte``) still apply.
    dimensions: Optional[list] = None
    # A gate beyond ``access`` on every dataset surface (browse, REST, MCP,
    # metrics, dashboards, reports, calendars): a permission, a list of them
    # (all needed) or ``callable(request) -> bool``. A dataset doesn't go
    # through its model's CRUDView, so a view's ``required_permission`` or
    # narrowing mixin doesn't reach it; repeat the gate here
    # (``datasets.W001`` flags one that doesn't).
    required_permission: PermissionGate | None = None
    # The deliberate opposite: this dataset is meant to be readable by people
    # its model's CRUDView refuses (a staff-wide total over restricted rows).
    # Silences ``datasets.W001``; says so in the code instead of by omission.
    wider_than_view: bool = False
    # Whether the rows depend on who asks (the fn scopes them by request.user).
    # A number captured as one person (a shared goal list's history, taken as
    # its maker) is then never shown to another. None = guessed: any dataset
    # whose fn takes the request (see :func:`rows_per_user`).
    per_user: Optional[bool] = None
    # Filterable text columns that hold free text (a message, a note, an
    # error): always a "contains…" text box, never probed for a dropdown of
    # distinct values (a probe over a log table is a full scan, and its values
    # aren't choices). A model ``TextField`` is treated so without being listed.
    free_text: Optional[list] = None
    # For a foreign-key column past the dropdown ceiling, the linked model's
    # fields its label (``str()``) is made of: ``{"depot": ["name"]}``. Only
    # narrows the search in the database; a match is always checked against
    # the label itself, so nothing the viewer isn't shown can match.
    search_labels: Optional[dict] = None
    # Column labels by name, for computed columns whose key isn't a good label.
    labels: Optional[dict] = None
    # Whose data this is (apps.smallstack.scopes). Blank = no scope.
    scope: str = ""

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.key.replace("_", " ").title()
        # Here, not in @dataset: a resolver builds DatasetDefs directly.
        for entry in self.measures or []:
            places = entry[4] if len(entry) > 4 else None
            if places is not None and (isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= 6):
                raise ValueError(
                    f"@dataset({self.key!r}): measure {entry[0]!r} decimals must be a whole number 0-6, got {places!r}"
                )


def add_register_hook(hook: Callable[["DatasetDef"], None]) -> None:
    """Register a callback invoked with each DatasetDef as it registers.

    Idempotent. Fires for *future* register() calls, not retroactively — call
    it after processing the datasets already present.
    """
    if hook not in _on_register_hooks:
        _on_register_hooks.append(hook)


def register(dfn: "DatasetDef") -> "DatasetDef":
    """Register a DatasetDef. First-wins on key (mirrors CRUDView._registry)."""
    existing = _dataset_registry.get(dfn.key)
    if existing is not None:
        logger.warning("dataset %r already registered — keeping the first", dfn.key)
        return existing
    _dataset_registry[dfn.key] = dfn
    for hook in _on_register_hooks:
        try:
            hook(dfn)
        except Exception:
            logger.exception("dataset register hook failed for %s", dfn.key)
    return dfn


def dataset(
    key: str,
    *,
    label: str = "",
    description: str = "",
    columns: Optional[list] = None,
    filterable: Optional[list] = None,
    filters: Optional[list] = None,  # deprecated alias for filterable
    measures: Optional[list] = None,
    enable_api: bool = False,
    enable_mcp: bool = False,
    mcp_access: str = "staff",
    link: Any = None,
    access: str = "staff",
    units: Optional[dict] = None,
    dimensions: Optional[list] = None,
    required_permission: PermissionGate | None = None,
    wider_than_view: bool = False,
    per_user: Optional[bool] = None,
    free_text: Optional[list] = None,
    search_labels: Optional[dict] = None,
    labels: Optional[dict] = None,
    scope: str = "",
) -> Callable[[Callable], Callable]:
    """Decorator: register a function returning a QuerySet as a named dataset.

    Example::

        @dataset("open_tickets", label="Open Tickets",
                 filterable=["status"], enable_mcp=True)
        def open_tickets(request=None):
            return Ticket.objects.filter(status="open")

    The function may take zero args or a single ``request`` arg (used for
    per-request scoping). The model is derived from the returned queryset, so
    no model/CRUDView declaration is needed.

    ``filterable=`` declares which columns MAY be filtered. (The *runtime* active
    filter values are the ``filters=`` arg on ``rows()``/``series()``/``scalar()``.)
    The old ``filters=`` decorator kwarg is a deprecated alias — accepted with a
    ``DeprecationWarning`` — kept for ≥2 minor releases.

    ``link=`` says where a row's object can be viewed. Left at ``None`` the
    framework resolves it: the model's CRUDView detail page, else the model's
    ``get_absolute_url()``. Pass a callable ``(obj) -> str | None``, or a URL
    route name reversed with ``pk=<obj.pk>``, to override; ``link=False`` opts
    out. The result is the ``url`` key on every row (rows, REST, MCP, CSV).

    ``access=`` says who may read the dataset through metrics, dashboards and
    reports: ``"staff"`` (default) or ``"auth"`` (any signed-in user — scope
    rows per user via the ``request`` arg). See :func:`user_may_read`.

    ``per_user=`` says whether the rows depend on who asks (the fn scopes by
    ``request.user``); unset, it is guessed true for any dataset whose fn
    takes the request (:func:`rows_per_user`). A number captured as one person
    over it is never shown to another.

    ``free_text=`` lists filterable text columns that hold free text (a
    message, a note): each is a "contains…" box and its bare key a substring
    match, and its values are never probed for a dropdown. A model
    ``TextField`` is free text without being listed.

    ``units=`` names a column's semantic unit (``"seconds"``, ``"minutes"``,
    ``"currency"``, ``"percent"``, …), shown as the schema column's ``unit``.

    ``dimensions=`` lists number columns that are categories rather than
    quantities (``dimensions=["pod", "fiscal_year"]``): builders group by them
    and don't offer them as a measure, and their type stays a number, so
    number filters apply. Don't declare such a column ``"string"`` to get the
    same (``datasets.W003``).

    ``required_permission=`` gates every dataset surface on a permission, a
    list of them, or ``callable(request) -> bool`` (the request may carry only
    ``.user``). Declare it when the model's CRUDView declares one: a dataset
    doesn't go through the view. ``wider_than_view=True`` says instead that
    the dataset is meant to be readable by people the view refuses.
    """
    if access not in ACCESS_LEVELS:
        raise ValueError(f"@dataset({key!r}): access must be one of {sorted(ACCESS_LEVELS)}, got {access!r}")
    if required_permission is not None and wider_than_view:
        raise ValueError(f"@dataset({key!r}): required_permission and wider_than_view=True contradict each other")
    for name, given in (
        ("columns", columns),
        ("filterable", filterable),
        ("filters", filters),
        ("dimensions", dimensions),
        ("free_text", free_text),
    ):
        if isinstance(given, str):
            # A bare string is iterable: dimensions="pod" became p, o, d.
            raise ValueError(f"@dataset({key!r}): {name}= takes a list of columns: {name}=[{given!r}]")
    if filters is not None:
        import warnings

        warnings.warn(
            "@dataset(filters=...) is deprecated; use filterable=... "
            "(the runtime rows()/series()/scalar() filters= arg is unchanged).",
            DeprecationWarning,
            stacklevel=2,
        )
        if filterable is None:
            filterable = filters

    def decorator(fn: Callable) -> Callable:
        register(
            DatasetDef(
                key=key,
                fn=fn,
                label=label,
                description=description,
                columns=columns,
                filterable=filterable,
                measures=measures,
                enable_api=enable_api,
                enable_mcp=enable_mcp,
                mcp_access=mcp_access,
                link=link,
                access=access,
                units=units,
                dimensions=list(dimensions) if dimensions else None,
                required_permission=required_permission,
                wider_than_view=wider_than_view,
                per_user=per_user,
                free_text=list(free_text) if free_text else None,
                search_labels=search_labels,
                labels=labels,
                scope=scope,
            )
        )
        return fn

    return decorator


def rows_per_user(dfn: "DatasetDef") -> bool:
    """Whether *dfn*'s rows can differ by who asks: its ``per_user``, or when
    unset, whether its function takes the request at all, whatever the tier
    (X1-3: a staff dataset can narrow rows between staff members too, e.g. an
    approval kind's view permission). A number computed as one person over such
    a dataset is theirs alone (``apps.dashboards`` masks a capture of it for
    anyone else); declare ``per_user=False`` when the request is taken but the
    rows are the same for everyone who may read them."""
    if dfn.per_user is not None:
        return dfn.per_user
    import inspect

    try:
        return len(inspect.signature(dfn.fn).parameters) >= 1
    except (TypeError, ValueError):
        return True


#: The in-app read tiers a dataset may declare (see ``DatasetDef.access``).
ACCESS_LEVELS = frozenset({"staff", "auth"})


def user_may_read(dfn: "DatasetDef", user: Any) -> bool:
    """Whether *user* may read *dfn* through an in-app surface (a metric card,
    a dashboard, a report). Staff may, and ``access="auth"`` admits any
    signed-in user, as long as :func:`user_may_view_model` holds. Anonymous
    users never may."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if not user_may_view_model(dfn, user):
        return False
    if getattr(user, "is_staff", False):
        return True
    return dfn.access == "auth"


def may_view_any(user: Any) -> bool:
    """Whether *user* may view at least one dataset: what a group-limited token
    needs to be offered the dataset tools and routes at all."""
    return any(user_may_view_model(dfn, user) for dfn in all_defs())


def user_may_view_model(dfn: "DatasetDef", user: Any) -> bool:
    """Whether *user* may see the rows of the model *dfn* reads.

    A dataset over a model that checks Django model permissions (accounts,
    API tokens and the other access models always do; otherwise when the
    model's CRUDView sets ``model_permissions``) needs that model's ``view``
    permission on every dataset surface, staff included, so a dataset can't
    show what the model's own pages refuse. The dataset's own
    ``required_permission``, when declared, must pass too. ``user=None`` is a
    trusted internal call. A dataset whose model can't be resolved is refused.
    """
    if user is None:
        return True
    from types import SimpleNamespace

    from apps.smallstack.scopes import may_see_scope

    if not may_see_scope(user, dfn.scope):
        return False

    from apps.smallstack.model_permissions import has_model_permission, model_checks_permissions, passes_gate
    from apps.smallstack.token_groups import is_limited

    if not passes_gate(dfn.required_permission, SimpleNamespace(user=user), owner=f"dataset {dfn.key!r}"):
        return False

    from .core import get_dataset

    try:
        ds = get_dataset(dfn.key)
        model = ds.model if ds is not None else None
    except Exception:  # noqa: BLE001 — fail closed
        logger.warning("dataset %r: couldn't resolve its model; refusing", dfn.key, exc_info=True)
        return False
    if model is None:
        return False
    # A group-limited token is always asked, so a metric can't read it a model
    # its groups don't grant.
    if not model_checks_permissions(model) and not is_limited(user):
        return True
    return has_model_permission(user, model, "view")


class DatasetResolver(Protocol):
    """A source of datasets that aren't declared in code (rows in a table, say)."""

    def get(self, key: str) -> Optional["DatasetDef"]: ...

    def all(self) -> Iterable["DatasetDef"]: ...


_resolvers: list[DatasetResolver] = []


def add_resolver(resolver: DatasetResolver) -> None:
    """Consult *resolver* for keys no ``@dataset`` declares. Idempotent."""
    if resolver not in _resolvers:
        _resolvers.append(resolver)


def get_def(key: str) -> Optional["DatasetDef"]:
    from apps.smallstack.scopes import looks_missing

    found = _dataset_registry.get(key)
    if found is None:  # a dataset declared in code always wins
        found = next((d for r in _resolvers if (d := _resolve_one(r, key)) is not None), None)
    if found is not None and looks_missing(found.scope):
        return None  # looked up as someone outside its scope: it looks missing
    return found


def all_defs(*, dynamic: bool = True) -> Iterator["DatasetDef"]:
    yield from list(_dataset_registry.values())
    if not dynamic:
        return
    seen = set(_dataset_registry)
    for resolver in _resolvers:
        for dfn in _resolve_all(resolver):
            if dfn.key not in seen:
                seen.add(dfn.key)
                yield dfn


# A resolver is a project's hook (rows in its own table, say): one that raises
# or hands back something that isn't a DatasetDef is logged and skipped, as a
# policy that raises is, so a broken lookup costs its own datasets, not every
# page that lists datasets.


def _resolve_one(resolver: DatasetResolver, key: str) -> Optional["DatasetDef"]:
    try:
        found = resolver.get(key)
    except Exception:  # noqa: BLE001 -- a broken resolver resolves nothing
        logger.exception("dataset resolver %r raised looking up %r; skipping it", resolver, key)
        return None
    if found is not None and not isinstance(found, DatasetDef):
        logger.error("dataset resolver %r returned %r for %r, not a DatasetDef; skipping it", resolver, found, key)
        return None
    return found


def _resolve_all(resolver: DatasetResolver) -> list["DatasetDef"]:
    try:
        found = list(resolver.all() or ())
    except Exception:  # noqa: BLE001 -- a broken resolver resolves nothing
        logger.exception("dataset resolver %r raised listing its datasets; skipping it", resolver)
        return []
    good = [d for d in found if isinstance(d, DatasetDef)]
    if len(good) != len(found):
        logger.error("dataset resolver %r listed something that isn't a DatasetDef; skipping it", resolver)
    return good


def unregister(key: str) -> None:
    """Test helper — remove a dataset from the registry."""
    _dataset_registry.pop(key, None)
