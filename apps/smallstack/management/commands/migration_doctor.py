"""``manage.py migration_doctor`` — are the migrations this deploy runs safe to run?

Reads the migrations ``migrate`` would apply (or, with ``--all``, every one of
the project's own) and reports what locks a busy Postgres table or breaks the
release still serving during a rolling deploy, with the safe way to write each.
The rules and their reasons are in ``apps/smallstack/migration_checks.py``.

    manage.py migration_doctor                  # what the next migrate runs
    manage.py migration_doctor --postgres       # rate locks as production (Postgres) will
    manage.py migration_doctor --all blog       # review one app's whole history
    manage.py migration_doctor --strict --json  # CI: exit 1 on warnings too

Exits 1 when there's an error (``--strict``: a warning too), else 0. Mark a
migration you've reviewed with a ``# migration_doctor: reviewed`` comment line and its
warnings drop to info; an error stays an error (it fails whatever the table).
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.smallstack.migration_checks import ERROR, INFO, WARNING, Finding, check_migrations


class Command(BaseCommand):
    help = "Check the migrations a deploy runs for table locks and breaks to the release still serving."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("app_labels", nargs="*", help="only these apps")
        parser.add_argument("--all", action="store_true", help="every migration, applied ones too (the project's apps)")
        parser.add_argument(
            "--postgres", action="store_true", help="rate locks as on Postgres, whatever this database is"
        )
        parser.add_argument("--database", default="default")
        parser.add_argument("--strict", action="store_true", help="exit 1 on warnings, not only errors")
        parser.add_argument("--quiet", action="store_true", help="leave out info findings")
        parser.add_argument("--json", action="store_true")

    def handle(self, *args: Any, **opts: Any) -> None:
        findings = check_migrations(
            database=opts["database"],
            app_labels=opts["app_labels"],
            include_applied=opts["all"],
            postgres=True if opts["postgres"] else None,
        )
        if opts["quiet"]:
            findings = [f for f in findings if f.severity != INFO]
        counts = Counter(f.severity for f in findings)
        if opts["json"]:
            self.stdout.write(
                json.dumps({"findings": [f.as_dict() for f in findings], "counts": dict(counts)}, indent=2)
            )
        else:
            self._print(findings, counts, scope="every migration" if opts["all"] else "the unapplied migrations")
        if counts[ERROR] or (opts["strict"] and counts[WARNING]):
            raise CommandError(f"{counts[ERROR]} error(s), {counts[WARNING]} warning(s)", returncode=1)

    def _print(self, findings: list[Finding], counts: Counter[str], *, scope: str) -> None:
        if not findings:
            self.stdout.write(self.style.SUCCESS(f"No findings in {scope}."))
            return
        style = {ERROR: self.style.ERROR, WARNING: self.style.WARNING, INFO: self.style.HTTP_INFO}
        current = None
        for f in findings:
            where = f"{f.app_label}.{f.migration}"
            if where != current:
                current = where
                applied = " (applied)" if f.applied else ""
                self.stdout.write(self.style.MIGRATE_HEADING(f"\n{where}{applied}"))
            self.stdout.write(f"  {style[f.severity](f.severity.upper().ljust(7))} {f.operation}")
            self.stdout.write(f"          {f.message}")
            if f.hint:
                self.stdout.write(f"          → {f.hint}")
        summary = ", ".join(
            f"{counts[s]} {s}{'' if counts[s] == 1 else 's'}" for s in (ERROR, WARNING, INFO) if counts[s]
        )
        self.stdout.write(f"\n{summary} in {scope}.")
