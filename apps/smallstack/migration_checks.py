"""Migrations that are safe to deploy: what ``manage.py migration_doctor`` reads.

A migration that runs instantly on a laptop's SQLite can lock a busy Postgres
table for minutes, and a deploy that runs migrations while the previous release
is still serving (Kamal, or any rolling deploy) breaks that release if the
schema moves out from under it. Neither shows up in tests. This module reads the
migrations a deploy would run, operation by operation, and says which ones do
either, with the usual safe way to write them.

Two kinds of finding:

* **Locks** (``warning`` on Postgres, ``info`` elsewhere): building an index,
  validating a constraint, ``SET NOT NULL`` or a type change rewrites or scans
  the whole table while writes wait. Use ``AddIndexConcurrently`` /
  ``AddConstraintNotValid`` + ``ValidateConstraint`` (``django.contrib.postgres``)
  in a migration with ``atomic = False``, or split the change.
* **The release still running** (``warning`` everywhere): dropping or renaming a
  column or table, or adding a ``NOT NULL`` column with no lasting default, fails
  the old code's queries until it stops. Ship it in two releases.

And ``error`` for what goes wrong outright: a unique field added with a callable
default gives every existing row the *same* value, so the migration fails.

Nothing here applies to a table the same deploy creates (it's empty and no old
code knows it). A migration with a ``# migration_doctor: reviewed`` comment line
has its warnings reported as ``info``: someone checked them (a small table, a
maintenance window). Its errors stay errors: those fail whatever the table's
size or the hour.
"""

from __future__ import annotations

import inspect
import re
import sys
from dataclasses import asdict, dataclass, replace
from typing import Any, Iterable

from django.db import connections
from django.db.migrations import operations as ops
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.migration import Migration
from django.db.migrations.state import ProjectState
from django.db.models import NOT_PROVIDED, Field

ERROR = "error"
WARNING = "warning"
INFO = "info"
SEVERITIES = (ERROR, WARNING, INFO)

REVIEWED_MARKER = "migration_doctor: reviewed"
#: The marker exactly, as a Python comment (read with tokenize, so a line in a
#: docstring or a string doesn't count, nor a comment with more after it).
_REVIEWED_COMMENT = re.compile(r"#\s*" + re.escape(REVIEWED_MARKER) + r"\s*")

LOCK_HINT_INDEX = (
    "On a large table, build it with django.contrib.postgres.operations.AddIndexConcurrently "
    "in a migration with atomic = False."
)
OLD_CODE_HINT = (
    "Ship it in two releases: first stop using it in the code (SeparateDatabaseAndState leaves the "
    "column or table in place), then drop or rename it in the next release."
)


@dataclass(frozen=True)
class Finding:
    severity: str
    app_label: str
    migration: str
    operation: str
    message: str
    hint: str = ""
    applied: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _describe(operation: Any) -> str:
    try:
        return str(operation.describe())
    except Exception:  # noqa: BLE001 — a custom operation without describe()
        return type(operation).__name__


def is_reviewed_source(source: str) -> bool:
    """Whether a migration's source carries the ``# migration_doctor: reviewed``
    comment: a real comment (not a line inside a docstring) saying only that."""
    import io
    import tokenize

    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if (
                token.type == tokenize.COMMENT
                and _REVIEWED_COMMENT.fullmatch(token.string)
                and token.line.strip() == token.string.strip()  # a line of its own, not after code (G3-11)
            ):
                return True
    except (tokenize.TokenError, SyntaxError):
        return False
    return False


def _is_reviewed(migration: Migration) -> bool:
    module = sys.modules.get(type(migration).__module__)
    if module is None:
        return False
    try:
        return is_reviewed_source(inspect.getsource(module))
    except (OSError, TypeError):
        return False


def as_reviewed(finding: Finding) -> Finding:
    """``finding`` from a migration marked reviewed: a warning becomes info
    (someone judged the lock or the old release acceptable); an error stays an
    error, because what it reports fails outright."""
    if finding.severity == WARNING:
        return replace(finding, severity=INFO, message=finding.message + " (marked reviewed)")
    if finding.severity == ERROR:
        return replace(finding, message=finding.message + " (marked reviewed, but this fails on any table with rows)")
    return finding


def _field_of(state: ProjectState, app_label: str, model_name: str, name: str) -> Field | None:
    model = state.models.get((app_label, model_name.lower()))
    if model is None:
        return None
    field = model.fields.get(name)
    return field if isinstance(field, Field) else None


def _indexed(field: Field) -> bool:
    return bool((getattr(field, "db_index", False) or field.unique) and not field.primary_key)


def _has_lasting_default(field: Field) -> bool:
    """Whether the column keeps a default in the database after the migration.

    Only ``db_default`` does. A model ``default=`` (kept or one-off) is Django's:
    ``AddField`` sets it as the column's DEFAULT to back-fill the existing rows,
    then drops it, so the release still serving (whose model has no such field)
    inserts NULL and fails (evaluation 56, P1-9)."""
    return field.db_default is not NOT_PROVIDED


def _type_change(old: Field, new: Field) -> str:
    """Why changing ``old`` to ``new`` rewrites the column, or ""."""
    if old.get_internal_type() != new.get_internal_type():
        return f"its type changes ({old.get_internal_type()} → {new.get_internal_type()})"
    old_len, new_len = getattr(old, "max_length", None), getattr(new, "max_length", None)
    if old_len and new_len and new_len < old_len:
        return f"its max_length shrinks ({old_len} → {new_len})"
    for attr in ("max_digits", "decimal_places"):
        if getattr(old, attr, None) != getattr(new, attr, None):
            return f"its {attr} changes"
    return ""


class _Inspector:
    """Findings for one migration's operations, against the state before each."""

    def __init__(self, app_label: str, migration: Migration, *, postgres: bool, fresh: set[tuple[str, str]]) -> None:
        self.app_label = app_label
        self.migration = migration
        self.lock = WARNING if postgres else INFO
        self.fresh = fresh  # (app_label, model) tables this deploy creates
        self.findings: list[Finding] = []

    def _add(self, severity: str, operation: Any, message: str, hint: str = "") -> None:
        self.findings.append(
            Finding(severity, self.app_label, self.migration.name, _describe(operation), message, hint)
        )

    def _existing(self, model_name: str) -> bool:
        return (self.app_label, model_name.lower()) not in self.fresh

    def inspect(self, operation: Any, state: ProjectState) -> None:
        name = type(operation).__name__
        if isinstance(operation, ops.CreateModel):
            self.fresh.add((self.app_label, operation.name_lower))
            return
        if isinstance(operation, ops.RunPython):
            if operation.reverse_code is None:
                self._add(
                    INFO,
                    operation,
                    "This RunPython has no reverse_code, so a rollback past it fails.",
                    "Pass reverse_code=migrations.RunPython.noop if undoing it needs nothing.",
                )
            return
        if isinstance(operation, ops.RunSQL):
            self._add(INFO, operation, "Raw SQL: check by hand what it locks and for how long.")
            return
        model_name = (
            getattr(operation, "model_name", None) or getattr(operation, "old_name", None)
            if isinstance(operation, ops.RenameModel)
            else getattr(operation, "model_name", None) or getattr(operation, "name", None)
        )
        if not model_name or not self._existing(str(model_name)):
            return
        if isinstance(operation, ops.AddField):
            self._add_field(operation)
        elif isinstance(operation, ops.AlterField):
            old = _field_of(state, self.app_label, operation.model_name, operation.name)
            if old is not None:
                self._alter_field(operation, old)
        elif isinstance(operation, ops.RemoveField):
            self._add(
                WARNING,
                operation,
                f"Drops {operation.model_name}.{operation.name}: the release still serving during the deploy "
                "selects it and fails until it stops.",
                OLD_CODE_HINT,
            )
        elif isinstance(operation, ops.DeleteModel):
            self._add(
                WARNING,
                operation,
                f"Drops the {operation.name} table: the release still serving during the deploy may query it.",
                OLD_CODE_HINT,
            )
        elif isinstance(operation, (ops.RenameField, ops.RenameModel, ops.AlterModelTable)):
            self._add(
                WARNING,
                operation,
                "Renames a column or table: the release still serving during the deploy uses the old name "
                "and fails until it stops.",
                "Add the new name alongside the old one, move the code over, then drop the old in a later release.",
            )
        elif name == "AddIndex":
            self._add(
                self.lock,
                operation,
                "Builds an index: Postgres blocks writes to the table until it's done.",
                LOCK_HINT_INDEX,
            )
        elif name == "AddConstraint":
            self._add_constraint(operation)
        elif isinstance(operation, (ops.AlterUniqueTogether, ops.AlterIndexTogether)):
            if operation.option_value:
                self._add(
                    self.lock,
                    operation,
                    "Builds an index: Postgres blocks writes to the table until it's done.",
                    LOCK_HINT_INDEX,
                )

    def _add_field(self, operation: ops.AddField) -> None:
        field = operation.field
        if field.many_to_many:
            return  # a new join table
        if field.unique and callable(field.default) and field.db_default is NOT_PROVIDED:
            self._add(
                ERROR,
                operation,
                f"{operation.model_name}.{operation.name} is unique with a callable default: Django works it out "
                "once, so every existing row gets the same value and the migration fails.",
                "Add it nullable and not unique, fill each row in a RunPython, then make it unique "
                "(Django's 'Migrations that add unique fields').",
            )
        elif not field.null and not _has_lasting_default(field):
            model_default = (
                " (its default= fills the existing rows, but Django drops it from the column afterwards)"
                if field.default is not NOT_PROVIDED
                else ""
            )
            self._add(
                WARNING,
                operation,
                f"Adds {operation.model_name}.{operation.name} as NOT NULL with no lasting default{model_default}: "
                "the release still serving during the deploy inserts rows without it, and they fail.",
                "Give it a db_default (db_default=False beside default=False), or add it null=True now and make it "
                "required in a later release.",
            )
        checked_fk = bool(field.is_relation and getattr(field, "db_constraint", False))
        if _indexed(field) or checked_fk:
            what = "an index and a foreign key check" if checked_fk else "an index"
            self._add(
                self.lock,
                operation,
                f"Adds {operation.model_name}.{operation.name} with {what}: Postgres blocks writes to the "
                "table while it builds.",
                "On a large table, add the column without the index, then AddIndexConcurrently "
                "(atomic = False) in its own migration.",
            )

    def _alter_field(self, operation: ops.AlterField, old: Field) -> None:
        new = operation.field
        where = f"{operation.model_name}.{operation.name}"
        if old.null and not new.null:
            self._add(
                WARNING,
                operation,
                f"Makes {where} NOT NULL: Postgres scans the table while writes wait, the migration fails if a "
                "row is still null, and the release still serving may write nulls.",
                "Fill the nulls first, and make it required in a release after the code always sets it.",
            )
        if (old.db_column or None) != (new.db_column or None):  # state fields aren't bound: no .column
            self._add(
                WARNING,
                operation,
                f"Renames the column behind {where}: the release still serving during the deploy uses the old "
                "name and fails until it stops.",
                OLD_CODE_HINT,
            )
        rewrite = _type_change(old, new)
        if rewrite:
            self._add(
                self.lock,
                operation,
                f"Rewrites {where} because {rewrite}: Postgres locks the table while it does.",
                "On a large table, add a new column, backfill it in batches, and switch over.",
            )
        if _indexed(new) and not _indexed(old):
            self._add(
                self.lock, operation, f"Indexes {where}: Postgres blocks writes until it's built.", LOCK_HINT_INDEX
            )

    def _add_constraint(self, operation: Any) -> None:
        from django.db.models import CheckConstraint, UniqueConstraint

        constraint = operation.constraint
        if isinstance(constraint, UniqueConstraint):
            self._add(
                self.lock,
                operation,
                f"Adds the unique constraint {constraint.name}: Postgres builds its index while writes wait, "
                "and the migration fails on any duplicate rows.",
                "On a large table, CREATE UNIQUE INDEX CONCURRENTLY first, then attach it as the constraint.",
            )
        elif isinstance(constraint, CheckConstraint):
            self._add(
                self.lock,
                operation,
                f"Adds the check constraint {constraint.name}: Postgres checks every row while writes wait.",
                "Use django.contrib.postgres.operations.AddConstraintNotValid, then ValidateConstraint "
                "in a later migration.",
            )


def check_migrations(
    *,
    database: str = "default",
    app_labels: Iterable[str] = (),
    include_applied: bool = False,
    postgres: bool | None = None,
) -> list[Finding]:
    """Findings for the migrations a ``migrate`` on ``database`` would run.

    ``include_applied`` reads every migration of ``app_labels`` (of the project's
    own apps when none are named) instead, to review history. ``postgres`` rates
    locks as warnings even when ``database`` isn't Postgres (a SQLite dev box
    checking what production will do); it defaults to whether it is."""
    from django.apps import apps
    from django.conf import settings

    connection = connections[database]
    if postgres is None:
        postgres = connection.vendor == "postgresql"
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    applied = set(loader.applied_migrations or {})
    labels = set(app_labels)
    if include_applied and not labels:
        base = str(settings.BASE_DIR)
        labels = {c.label for c in apps.get_app_configs() if str(c.path).startswith(base)}

    plan: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for leaf in sorted(loader.graph.leaf_nodes()):
        for node in loader.graph.forwards_plan(leaf):
            if node not in seen:
                seen.add(node)
                plan.append(node)

    state = ProjectState(real_apps=set(loader.unmigrated_apps))
    fresh: set[tuple[str, str]] = set()
    findings: list[Finding] = []
    for key in plan:
        app_label, _name = key
        migration = loader.graph.nodes[key]
        is_applied = key in applied
        selected = (include_applied or not is_applied) and (not labels or app_label in labels)
        inspector = _Inspector(app_label, migration, postgres=postgres, fresh=fresh if not is_applied else set())
        for operation in migration.operations:
            if selected:
                inspector.inspect(operation, state)
            elif isinstance(operation, ops.CreateModel) and not is_applied:
                fresh.add((app_label, operation.name_lower))
            operation.state_forwards(app_label, state)
        if not selected:
            continue
        reviewed = _is_reviewed(migration)
        for finding in inspector.findings:
            finding = replace(finding, applied=is_applied)
            findings.append(as_reviewed(finding) if reviewed else finding)
    return findings
