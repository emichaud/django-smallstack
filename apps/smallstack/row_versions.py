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
save moves it) except bookkeeping the system rewrites as the row is *used*: a
model names those in ``row_version_ignore`` (``APIToken`` its ``last_used_at``
and ``request_count``), and an account's ``last_login`` is always left out.
Otherwise a token in use, or a schedule that ticks, could never be edited.
Models with a version of their own (runbook documents, dashboard layouts) keep
theirs.

The comparison runs inside the write's transaction with the row locked
(``select_for_update``; SQLite's IMMEDIATE transactions serialize writers), so
two writers holding the same version can't both pass it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from django.db import models

#: The MCP result key and argument, and ``sc``'s, for a row's version.
RESULT_KEY = "row_version"
ARGUMENT = "if_version"


def _digest(values: dict[str, Any]) -> str:
    encoded = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()[:32]


def _ignored(model: type[models.Model]) -> set[str]:
    from django.contrib.auth.base_user import AbstractBaseUser

    ignored = set(getattr(model, "row_version_ignore", ()) or ())
    if issubclass(model, AbstractBaseUser):
        ignored.add("last_login")  # rewritten by every sign-in
    return ignored


def stored_version(model: type[models.Model], pk: Any, *, lock: bool = False) -> str | None:
    """The version of row ``pk`` as stored, or None when it doesn't exist.

    Read from the database, not an instance, so what a form or a hook holds in
    memory never disagrees with what a later reader sees. ``lock=True`` takes
    the row lock: call it inside ``transaction.atomic()``."""
    ignored = _ignored(model)
    names = [f.attname for f in model._meta.concrete_fields if f.name not in ignored and f.attname not in ignored]
    qs = model._base_manager.filter(pk=pk)
    if lock:
        qs = qs.select_for_update()
    row = qs.values(*names).first()
    return None if row is None else _digest(row)


def version_of(obj: models.Model) -> str:
    """``obj``'s stored version ("" for a row that no longer exists)."""
    return stored_version(type(obj), obj.pk) or ""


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
    wanted = [expected] if isinstance(expected, str) else list(expected)
    current = stored_version(type(obj), obj.pk, lock=True) or ""
    if current and ("*" in wanted or current in wanted):
        return
    raise VersionMismatch(current)


def parse_if_match(header: str) -> list[str] | None:
    """The entity tags of an ``If-Match`` header; None when it's absent.

    A header that is present but names no tag (``""``, ``,``) gives ``[]``,
    which :func:`check` refuses: an empty entity tag never matches (RFC 9110).
    Weak tags (``W/"…"``) are taken as strong ones: a row version has no weak
    form, and a proxy that weakened it shouldn't make every write fail."""
    header = (header or "").strip()
    if not header:
        return None
    tags = []
    for part in header.split(","):
        tag = part.strip()
        if tag.startswith("W/"):
            tag = tag[2:]
        tags.append(tag.strip('"'))
    return [t for t in tags if t]


def etag(version: str) -> str:
    return f'"{version}"'
