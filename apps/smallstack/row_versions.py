"""Row versions: edits that don't overwrite each other.

A person in the browser, an agent over MCP and a script over REST can all edit
the same row. Without a check, the last write wins and the earlier one is lost
without a word. A *row version* is a short hash of the row as stored; a writer
that read version V sends it back with its change, and the write is made only
while the row is still at V. Otherwise nothing is saved and the writer is told
to read the row again (REST: ``412``, MCP: ``conflict``, ``sc``: an error).

The check is optional and costs nothing when unused: REST sends the version as
the detail response's ``ETag`` and takes it in ``If-Match``; the generated MCP
tools return ``row_version`` and take ``if_version``; ``sc get`` prints it and
``sc set`` / ``sc rm`` take ``--if-version``. Every model gets it, with no field
to add: the hash covers every stored column (``updated_at`` included, so any
save moves it) and the model's own many-to-many fields (a group's permissions)
except bookkeeping the system rewrites as the row is *used*: a
model names those in ``row_version_ignore`` (``APIToken`` its ``last_used_at``
and ``request_count``), and an account's ``last_login`` is always left out.
Otherwise a token in use, or a schedule that ticks, could never be edited.
Models with a version of their own (runbook documents, dashboard layouts) keep
theirs.

An edit *page* carries a narrower version (:func:`page_version`): the same
columns, but only the many-to-many fields its form shows or saves. An account's
edit page doesn't edit its groups, so a membership change made while it is open
doesn't refuse its save (G5-2); a group's page edits its permissions, so a
change to them does. REST and MCP always cover every many-to-many field.

The comparison runs inside the write's transaction with the row locked
(``select_for_update``; SQLite's IMMEDIATE transactions serialize writers), so
two writers holding the same version can't both pass it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any, TypeVar

from django.db import models

_M = TypeVar("_M", bound=models.Model)

#: The MCP result key and argument, and ``sc``'s, for a row's version.
RESULT_KEY = "row_version"
ARGUMENT = "if_version"
#: The browser edit form's hidden input carrying the version it was opened at.
FORM_INPUT = "_row_version"
#: The one template every edit page says "someone saved this meanwhile" with.
STALE_TEMPLATE = "smallstack/includes/stale_version_message.html"


def _digest(values: dict[str, Any]) -> str:
    encoded = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()[:32]


def _ignored(model: type[models.Model]) -> set[str]:
    from django.contrib.auth.base_user import AbstractBaseUser

    ignored = set(getattr(model, "row_version_ignore", ()) or ())
    if issubclass(model, AbstractBaseUser):
        ignored.add("last_login")  # rewritten by every sign-in
    return ignored


def stored_version(
    model: type[models.Model],
    pk: Any,
    *,
    lock: bool = False,
    many_to_many: Iterable[str] | None = None,
    fields: Iterable[str] | None = None,
) -> str | None:
    """The version of row ``pk`` as stored, or None when it doesn't exist.

    Read from the database, not an instance, so what a form or a hook holds in
    memory never disagrees with what a later reader sees. ``lock=True`` takes
    the row lock: call it inside ``transaction.atomic()``. ``many_to_many``
    names the many-to-many fields to cover (every one when None), ``fields``
    the columns (every one when None): a page's narrower version."""
    ignored = _ignored(model)
    only = None if fields is None else set(fields)
    names = [
        f.attname
        for f in model._meta.concrete_fields
        if f.name not in ignored and f.attname not in ignored and (only is None or f.name in only or f.primary_key)
    ]
    qs = model._base_manager.filter(pk=pk)
    if lock:
        qs = qs.select_for_update()
    row = qs.values(*names).first()
    if row is None:
        return None
    # A many-to-many field is part of the row as an editor sees it (a group's
    # permissions, a post's tags), though it lives in a table of its own: a
    # change to it moves the version too (G3-5).
    covered = None if many_to_many is None else set(many_to_many)
    for field in model._meta.many_to_many:
        if field.name in ignored or (covered is not None and field.name not in covered):
            continue
        through: Any = field.remote_field.through
        source, target = field.m2m_field_name(), field.m2m_reverse_field_name()  # type: ignore[attr-defined]
        row[field.name] = sorted(
            map(str, through._base_manager.filter(**{f"{source}_id": pk}).values_list(f"{target}_id", flat=True))
        )
    return _digest(row)


def version_of(obj: models.Model) -> str:
    """``obj``'s stored version ("" for a row that no longer exists)."""
    return stored_version(type(obj), obj.pk) or ""


def form_many_to_many(model: type[models.Model], form: Any) -> list[str]:
    """The many-to-many fields of ``model`` an edit page's ``form`` (a form or
    form class) shows or saves: those it has a field for, and those it names in
    ``row_version_many_to_many`` (a form that saves them some other way: a
    post's tags through a text box, a dashboard's shares cleared on handover)."""
    names = set(getattr(form, "fields", None) or getattr(form, "base_fields", None) or ())
    names |= set(getattr(form, "row_version_many_to_many", ()) or ())
    return [f.name for f in model._meta.many_to_many if f.name in names]


def page_version(obj: models.Model, form: Any, *, lock: bool = False) -> str:
    """The version an edit page carries for ``obj``: every stored column, and
    the many-to-many fields its ``form`` shows or saves (:func:`form_many_to_many`),
    not the others. An account's page doesn't edit its groups, so a membership
    change doesn't refuse its save (G5-2). "" for a row that no longer exists."""
    model = type(obj)
    return stored_version(model, obj.pk, lock=lock, many_to_many=form_many_to_many(model, form)) or ""


def combined(*versions: str) -> str:
    """One version for a page that saves several rows (an account and its
    profile): "" when the first (the page's own row) is gone."""
    if not versions or not versions[0]:
        return ""
    return versions[0] if len(versions) == 1 else _digest({"rows": list(versions)})


class VersionMismatch(Exception):
    """The row isn't at the version the writer read. ``current`` is its version
    now ("" when it was deleted)."""

    def __init__(self, current: str) -> None:
        self.current = current
        super().__init__(mismatch_message(current))


def mismatch_message(current: str) -> str:
    if not current:
        return "This row was deleted since you read it; nothing was saved."
    return (
        f"This row changed since you read it (its version is now {current}); nothing was saved. "
        "Read it again and re-apply your change."
    )


def check(obj: models.Model, expected: str | list[str] | None) -> None:
    """Raise :class:`VersionMismatch` unless ``obj``'s row is at ``expected``.

    ``None`` (or ``""``) checks nothing; ``"*"`` only that the row still
    exists. An empty *list* is a version that was sent but names none (an
    ``If-Match: ""``): it never matches, so the write is refused rather than
    made unchecked. Locks the row, so call it inside the write's
    ``transaction.atomic()`` and make the write in the same block."""
    if expected is None or expected == "":
        return
    compare(stored_version(type(obj), obj.pk, lock=True) or "", expected)


def compare(current: str, expected: str | list[str] | None) -> None:
    """Raise :class:`VersionMismatch` unless ``current`` (a version just read,
    under the row lock) is ``expected``; :func:`check`'s rules."""
    if expected is None or expected == "":
        return
    wanted = [expected] if isinstance(expected, str) else list(expected)
    if current and ("*" in wanted or current in wanted):
        return
    raise VersionMismatch(current)


#: What a tag that can never match is kept as: a quoted ``"*"`` (an opaque tag
#: spelled *, not the wildcard) or something that isn't a tag at all (``W/*``).
_NEVER = '"never"'


def parse_if_match(header: str | None) -> list[str] | None:
    """The entity tags of an ``If-Match`` header; None when it's absent.

    Read strictly (RFC 9110), since a lenient reading turns the check off:
    a header that is present but names no tag (empty, spaces, ``""``, ``,``)
    gives ``[]``, which :func:`check` refuses; only a bare ``*`` on its own is
    the wildcard (a quoted ``"*"`` is an ordinary tag, ``W/*`` no tag at all,
    and neither matches). Weak tags (``W/"…"``) are taken as strong ones: a row
    version has no weak form, and a proxy that weakened it shouldn't make every
    write fail. An unquoted version (``abc…``, as ``sc`` and hand-written
    clients send it) is taken as that version."""
    if header is None:
        return None
    header = header.strip()
    if header == "*":
        return ["*"]
    tags = []
    for part in header.split(","):
        tag = part.strip()
        if not tag:
            continue
        weak = tag.startswith("W/")
        if weak:
            tag = tag[2:]
        if len(tag) >= 2 and tag[0] == tag[-1] == '"':
            tag = tag[1:-1]
            if tag == "*":
                tag = _NEVER
        elif weak or tag == "*" or '"' in tag:
            tag = _NEVER  # W/ without a quoted tag, a * inside a list, a stray quote
        if tag:
            tags.append(tag)
    return tags


def etag(version: str) -> str:
    return f'"{version}"'


# -- edit pages ----------------------------------------------------------------------------
#
# A CRUDView's edit page does all of this itself (crud._CRUDUpdateBase). A page
# that saves on its own path (a studio editor, a settings page, a plain Django
# UpdateView) uses these three: ``{% row_version_input obj %}`` inside the form
# (crud_tags), :func:`refuse_if_stale` inside the save's transaction, and
# ``{% include "smallstack/includes/form_errors.html" %}`` where the form's own
# errors are shown, or :class:`RowVersionMixin` on an UpdateView.


def posted(request: Any) -> str | None:
    """The version an edit page was opened at, as its form posted it back."""
    return (request.POST.get(FORM_INPUT) or None) if request.method == "POST" else None


def stale_message(request: Any, exc: VersionMismatch) -> str:
    """The page's message for a refused save, with the way to reload it."""
    return stale_html(request, deleted=not exc.current)


def stale_html(request: Any, *, deleted: bool = False) -> str:
    """The shared message for a page whose own version check refused a save
    (the runbook content editor's), with the way to reload it."""
    from django.template.loader import render_to_string
    from django.utils.safestring import mark_safe

    return mark_safe(render_to_string(STALE_TEMPLATE, {"deleted": deleted, "reload_url": request.path}))


def refuse_if_stale(form: Any, request: Any, obj: models.Model, *, current: str | None = None) -> bool:
    """True, with the message on ``form``, when ``obj``'s row moved on since the
    page was opened; False (go ahead and save) otherwise, or when the page sent
    no version. Locks the row: call it inside the save's ``transaction.atomic()``.
    ``current`` is the page's own version read now under the lock, for a page
    whose version isn't the row's (:func:`page_version`, :func:`combined`)."""
    try:
        if current is None:
            check(obj, posted(request))
        else:
            compare(current, posted(request))
    except VersionMismatch as exc:
        form.add_error(None, stale_message(request, exc))
        return True
    return False


def refuse_post_if_stale(request: Any, obj: models.Model | None) -> bool:
    """For a page that writes back a row's values with no bound form (a rename
    box, a role field) and answers with a redirect: True, with the shared
    message queued for the next page, when ``obj`` moved on since the page was
    opened. Locks the row: call it inside the write's ``transaction.atomic()``."""
    from django.contrib import messages

    if obj is None:
        return False
    try:
        check(obj, posted(request))
    except VersionMismatch as exc:
        messages.error(request, stale_message(request, exc))
        return True
    return False


def stored_copy(obj: _M) -> _M:
    """``obj`` as stored, for a page re-shown after a refused save: validating a
    ModelForm writes the posted values onto its instance, so a header or title
    read from it would name what was refused (G2-3). ``obj`` when it's gone."""
    if obj.pk is None:
        return obj
    return type(obj)._base_manager.filter(pk=obj.pk).first() or obj


class RowVersionMixin:
    """For a Django ``UpdateView`` that isn't a CRUDView: the page carries the
    version it was opened at (``row_version`` / ``row_version_input`` in the
    context, as a CRUD edit page's), and a save over a change made meanwhile is
    refused with the form shown again."""

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)  # type: ignore[misc]
        context["row_version"] = posted(self.request) or page_version(  # type: ignore[attr-defined]
            self.object, context.get("form") or self.get_form_class()  # type: ignore[attr-defined]
        )
        context["row_version_input"] = FORM_INPUT
        return context

    def post(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        # UpdateView's post, with the check and the view's own form_valid (which
        # may save without calling super) in one transaction.
        from django.db import transaction

        self.object = self.get_object()  # type: ignore[attr-defined]
        form = self.get_form()  # type: ignore[attr-defined]
        if not form.is_valid():
            return self.form_invalid(form)
        with transaction.atomic():
            if refuse_if_stale(form, request, self.object, current=page_version(self.object, form, lock=True)):
                return self.form_invalid(form)
            return self.form_valid(form)  # type: ignore[attr-defined]

    def form_invalid(self, form: Any) -> Any:
        self.object = stored_copy(self.object)  # type: ignore[attr-defined]
        return super().form_invalid(form)  # type: ignore[misc]

