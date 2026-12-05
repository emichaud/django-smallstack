"""Management command for SQLite database backup."""

import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.mail import mail_admins
from django.core.management.base import BaseCommand

from apps.smallstack.models import BackupRecord
from apps.smallstack.views import _prune_backups, discard_backup_file, new_backup_path, scrub_backup


class Command(BaseCommand):
    help = "Create a safe SQLite database backup"

    def add_arguments(self, parser):
        parser.add_argument(
            "--keep",
            type=int,
            default=None,
            help="Keep only the N most recent backups, prune the rest",
        )
        parser.add_argument(
            "--output",
            type=str,
            default=None,
            help="Override destination file path",
        )

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        engine = db["ENGINE"]

        if "sqlite3" not in engine:
            # Record the skip so an unattended cron doesn't leave an empty
            # history that reads as "healthy". The Failed card + admin notify
            # now reflect that this engine isn't backed up.
            msg = (
                f"Backup skipped: the built-in backup system only supports SQLite, but this "
                f"database runs on {engine.split('.')[-1]}. Use pg_dump or your managed "
                f"provider's snapshots."
            )
            BackupRecord.objects.create(
                filename="",
                file_size=0,
                duration_ms=0,
                status="failed",
                error_message=msg,
                triggered_by="scheduler",
            )
            self.stderr.write(self.style.ERROR(msg))
            if getattr(settings, "ADMINS", []):
                try:
                    mail_admins(
                        subject="Database backup skipped (non-SQLite engine)",
                        message=msg,
                    )
                except Exception:
                    pass
            return

        db_path = db["NAME"]
        if not os.path.exists(db_path):
            self.stderr.write(self.style.ERROR(f"Database file not found: {db_path}"))
            return

        backup_dir = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
        backup_dir.mkdir(parents=True, exist_ok=True)

        # Remove the file on failure only if this run created it or wrote the
        # database into it (then it may hold unscrubbed keys): never a file
        # that was there and untouched (eval 48 G4-1).
        owned = False
        if options["output"]:
            dest_path = Path(options["output"])
            if dest_path.resolve() == Path(db_path).resolve():
                msg = f"--output is the database itself ({db_path}): choose another path."
                self.stderr.write(self.style.ERROR(msg))
                return
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            owned = not dest_path.exists()
            filename = dest_path.name
        else:
            dest_path = new_backup_path(backup_dir)
            owned = True
            filename = dest_path.name

        start = time.monotonic()
        try:
            source = sqlite3.connect(db_path)
            dest = sqlite3.connect(str(dest_path))
            with dest:
                source.backup(dest)
            owned = True
            source.close()
            dest.close()
            # No live sessions or bearer keys in the file (views.BACKUP_SCRUB).
            scrub_backup(dest_path)
            duration_ms = int((time.monotonic() - start) * 1000)
            file_size = os.path.getsize(dest_path)

            BackupRecord.objects.create(
                filename=filename,
                file_size=file_size,
                duration_ms=duration_ms,
                status="success",
                triggered_by="scheduler",
            )

            self.stdout.write(self.style.SUCCESS(f"Backup created: {dest_path} ({file_size:,} bytes, {duration_ms}ms)"))

        except Exception as e:
            if owned:
                discard_backup_file(dest_path)
            duration_ms = int((time.monotonic() - start) * 1000)
            BackupRecord.objects.create(
                filename="",
                file_size=0,
                duration_ms=duration_ms,
                status="failed",
                error_message=str(e),
                triggered_by="scheduler",
            )
            self.stderr.write(self.style.ERROR(f"Backup failed: {e}"))

            # Notify admins if email is configured
            if getattr(settings, "ADMINS", []):
                try:
                    mail_admins(
                        subject="Database backup failed",
                        message=f"Backup failed at {datetime.now()}\n\nError: {e}",
                    )
                except Exception:
                    pass
            return

        # Prune old backups (--keep overrides BACKUP_RETENTION)
        pruned = _prune_backups(triggered_by="scheduler", keep=options["keep"])

        for name in pruned:
            self.stdout.write(f"Pruned: {name}")
        if pruned:
            self.stdout.write(self.style.SUCCESS(f"Pruned {len(pruned)} old backup(s)"))
