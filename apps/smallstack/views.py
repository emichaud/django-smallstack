"""Views for SmallStack dashboard and SQLite database backup management."""

import logging
import os
import time
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from .dashboard import DashboardWidgetsMixin, get_dashboard_page
from .mixins import StaffRequiredMixin, SuperuserRequiredMixin
from .models import BackupRecord
from .pagination import paginate_queryset

logger = logging.getLogger(__name__)

#: How long the cookie banner's Accept is remembered (cookie_banner.js sets the same).
COOKIE_CONSENT_MAX_AGE = 365 * 24 * 3600


@require_POST
def cookie_consent(request: HttpRequest) -> HttpResponse:
    """The cookie banner's Accept without JavaScript: set the ``cookie_consent``
    cookie the banner checks, and go back to the page it was on (same site only).
    CSRF-protected, so another site can't record consent for a visitor."""
    next_url = request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = "/"
    response = redirect(next_url)
    response.set_cookie(
        "cookie_consent",
        "accepted",
        max_age=COOKIE_CONSENT_MAX_AGE,
        path="/",
        samesite="Lax",
        secure=request.is_secure(),
    )
    return response


class LayoutPreviewView(StaffRequiredMixin, TemplateView):
    """Staff-only page to preview different navigation layout combinations."""

    template_name = "smallstack/layout_preview.html"


class NavGuideView(StaffRequiredMixin, TemplateView):
    """Staff-only guide explaining sidebar, topbar, and contextual navigation."""

    template_name = "smallstack/nav_guide.html"


class SmallStackDashboardView(StaffRequiredMixin, DashboardWidgetsMixin, TemplateView):
    """Staff-only dashboard with at-a-glance widgets from each app.

    When an app has taken the page over (``dashboard.set_dashboard_page`` —
    apps.dashboards does), it draws it; this view still owns the route and
    the staff check. Otherwise: the fixed grid of registered widgets."""

    template_name = "smallstack/dashboard.html"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        page = get_dashboard_page()
        if page is not None:
            return page(request, *args, **kwargs)
        return super().get(request, *args, **kwargs)


def _get_db_info() -> dict[str, Any]:
    """Return database engine and file path info."""
    db = settings.DATABASES["default"]
    engine = db["ENGINE"]
    is_sqlite = "sqlite3" in engine
    db_path = db.get("NAME", "")
    db_size = 0
    if is_sqlite and db_path and os.path.exists(db_path):
        db_size = os.path.getsize(db_path)
    return {
        "engine": engine.split(".")[-1],
        "is_sqlite": is_sqlite,
        "db_path": db_path,
        "db_size": db_size,
    }


def _prune_backups(triggered_by: str = "manual", keep: int | None = None) -> list[str]:
    """Remove oldest backups beyond the keep count (defaults to BACKUP_RETENTION)."""
    from pathlib import Path

    from django.utils import timezone

    if keep is None:
        keep = getattr(settings, "BACKUP_RETENTION", None)
    # keep < 1 means "retention disabled" — keep everything. Treating 0 as a
    # real count made backups[keep:] = backups[0:] = ALL files, deleting the
    # just-created backup (then a 500 on download).
    if keep is None or keep < 1:
        return []

    backup_dir = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
    if not backup_dir.exists():
        return []

    backups = sorted(backup_dir.glob("db-*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    to_remove = backups[keep:]
    pruned = []
    for path in to_remove:
        path.unlink()
        # Mark the original success record as pruned
        updated = BackupRecord.objects.filter(filename=path.name, status="success", pruned_at__isnull=True).update(
            pruned_at=timezone.now()
        )
        if not updated:
            # No matching record found — create one for tracking
            BackupRecord.objects.create(
                filename=path.name,
                file_size=0,
                duration_ms=0,
                status="success",
                triggered_by=triggered_by,
                pruned_at=timezone.now(),
            )
        pruned.append(path.name)
    return pruned


#: What a backup leaves out, as ``(installed app, "module.Model", field)``:
#: ``field=None`` deletes every row, a field name blanks that column. A backup
#: is for restoring the site's data, and these are live credentials: a session
#: row is a signed-in browser (replaying its key acts as that account), and an
#: unredeemed OAuth code holds a bearer token's raw key until it is exchanged.
#: Restoring a backup signs everyone out, which is the point. Tables and
#: columns come from each model's ``_meta`` (never literals: the MCP app's
#: label is ``mcp_server``, and a hand-written ``mcp_…`` name silently missed).
#: An entry whose app isn't installed is skipped; one whose app is installed but
#: whose table isn't in the file fails the backup (:class:`BackupScrubError`).
BACKUP_SCRUB: list[tuple[str, str, str | None]] = [
    ("django.contrib.sessions", "django.contrib.sessions.models.Session", None),
    ("apps.mcp", "apps.mcp.models.OAuthAuthorizationCode", "raw_key"),
]


class BackupScrubError(RuntimeError):
    """A table the scrub must clear isn't in the backup file. The backup is
    refused (and its file removed) rather than written with credentials in it."""


def backup_scrub_statements() -> list[tuple[str, str]]:
    """``(table, SQL)`` for every scrub target installed in this project,
    named from the models' ``_meta``, plus the rows of any database cache."""
    from django.apps import apps as django_apps
    from django.utils.module_loading import import_string

    statements: list[tuple[str, str]] = []
    for app, model_path, field in BACKUP_SCRUB:
        if not django_apps.is_installed(app):
            continue
        model = import_string(model_path)
        table = model._meta.db_table
        if field is None:
            statements.append((table, f'DELETE FROM "{table}"'))  # noqa: S608
        else:
            column = model._meta.get_field(field).column
            statements.append(
                (table, f"""UPDATE "{table}" SET "{column}" = '' WHERE "{column}" <> ''""")  # noqa: S608
            )
    for cache in getattr(settings, "CACHES", {}).values():
        if cache.get("BACKEND", "").endswith("DatabaseCache") and cache.get("LOCATION"):
            table = str(cache["LOCATION"]).replace('"', "")
            statements.append((table, f'DELETE FROM "{table}"'))  # noqa: S608
    return statements


def scrub_backup(path: Any) -> None:
    """Clear live credentials from a backup file (:func:`backup_scrub_statements`),
    then ``VACUUM`` so the cleared rows are not left on free pages of the file.

    Raises :class:`BackupScrubError` if a target table is missing from the
    file, so a renamed table can't turn the scrub into a silent no-op."""
    import sqlite3

    statements = backup_scrub_statements()
    con = sqlite3.connect(str(path))
    try:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        missing = sorted({table for table, _ in statements if table not in tables})
        if missing:
            logger.error("backup scrub: table(s) %s not in %s; refusing the backup", ", ".join(missing), path)
            raise BackupScrubError(
                f"backup scrub: table(s) {', '.join(missing)} not in the backup, so their credentials "
                "can't be cleared (run migrate, or createcachetable for a database cache)"
            )
        with con:
            for _table, sql in statements:
                con.execute(sql)
        con.execute("VACUUM")
    finally:
        con.close()


def discard_backup_file(path: Any) -> None:
    """Remove a backup file that failed part-way (it may be unscrubbed)."""
    from pathlib import Path

    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        logger.exception("couldn't remove the failed backup %s", path)


def new_backup_path(backup_dir: Any) -> Any:
    """Claim a fresh ``db-<timestamp>[-n].sqlite3`` in ``backup_dir``.

    The file is created here (empty, which SQLite takes as an empty database),
    so two backups in the same second get two files instead of one
    overwriting the other (eval 48 G4-2)."""
    from datetime import datetime
    from pathlib import Path

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        path = Path(backup_dir) / (f"db-{stamp}.sqlite3" if n == 1 else f"db-{stamp}-{n}.sqlite3")
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            continue
        return path
    raise FileExistsError(f"no free backup name for {stamp} in {backup_dir}")


def _do_backup(triggered_by: str = "manual") -> BackupRecord:
    """Perform a SQLite backup and return the BackupRecord."""
    import sqlite3
    from pathlib import Path

    db = settings.DATABASES["default"]
    db_path = db["NAME"]
    backup_dir = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
    backup_dir.mkdir(parents=True, exist_ok=True)

    dest_path = new_backup_path(backup_dir)
    filename = dest_path.name

    start = time.monotonic()
    try:
        source = sqlite3.connect(db_path)
        dest = sqlite3.connect(str(dest_path))
        with dest:
            source.backup(dest)
        source.close()
        dest.close()
        scrub_backup(dest_path)
        duration_ms = int((time.monotonic() - start) * 1000)
        file_size = os.path.getsize(dest_path)

        record = BackupRecord.objects.create(
            filename=filename,
            file_size=file_size,
            duration_ms=duration_ms,
            status="success",
            triggered_by=triggered_by,
        )
        _prune_backups(triggered_by=triggered_by)
        return record
    except Exception as e:
        discard_backup_file(dest_path)
        duration_ms = int((time.monotonic() - start) * 1000)
        record = BackupRecord.objects.create(
            filename="",
            file_size=0,
            duration_ms=duration_ms,
            status="failed",
            error_message=str(e),
            triggered_by=triggered_by,
        )
        return record


class BackupPageView(SuperuserRequiredMixin, TemplateView):
    """Backup status page. Superusers only: a backup is a copy of the whole
    database, password hashes included, which no permission narrows."""

    template_name = "smallstack/backups.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        db_info = _get_db_info()
        context.update(db_info)
        context["backup_cron_enabled"] = getattr(settings, "BACKUP_CRON_ENABLED", False)
        records = BackupRecord.objects.all()
        page_obj = paginate_queryset(records, self.request, page_size=5)
        context["backup_records"] = page_obj
        context["page_obj"] = page_obj
        context["backup_dir"] = getattr(settings, "BACKUP_DIR", str(settings.BASE_DIR / "backups"))

        # Dashboard stats
        from django.db.models import Avg, Count, Q, Sum
        from django.utils import timezone

        stats = records.aggregate(
            total=Count("pk"),
            success_count=Count("pk", filter=Q(status="success", pruned_at__isnull=True)),
            failed_count=Count("pk", filter=Q(status="failed")),
            pruned_count=Count("pk", filter=Q(pruned_at__isnull=False)),
            avg_duration=Avg("duration_ms", filter=Q(status="success")),
            total_size=Sum("file_size", filter=Q(status="success", pruned_at__isnull=True)),
        )
        twenty_four_hours_ago = timezone.now() - timezone.timedelta(hours=24)
        context["recent_count"] = records.filter(
            status="success", pruned_at__isnull=True, created_at__gte=twenty_four_hours_ago
        ).count()
        context["total_backups"] = stats["total"]
        context["success_count"] = stats["success_count"]
        context["failed_count"] = stats["failed_count"]
        context["pruned_count"] = stats["pruned_count"]
        context["avg_duration"] = round(stats["avg_duration"] or 0)
        context["total_backup_size"] = stats["total_size"] or 0

        # Admin notification info
        admins = getattr(settings, "ADMINS", [])
        context["admins"] = admins
        # Read the default mailer's backend from MAILERS (Django 6.1), falling
        # back to the deprecated EMAIL_BACKEND for downstream projects that
        # haven't migrated yet.
        mailers = getattr(settings, "MAILERS", {}) or {}
        email_backend = mailers.get("default", {}).get("BACKEND", "") or getattr(
            settings, "EMAIL_BACKEND", ""
        )
        context["email_is_console"] = "console" in email_backend

        # Download feature flag
        context["backup_download_enabled"] = getattr(settings, "BACKUP_DOWNLOAD_ENABLED", True)

        # Backup settings for Configuration tab
        context["settings_info"] = {
            "backup_retention": getattr(settings, "BACKUP_RETENTION", 10),
            "backup_cron_enabled": getattr(settings, "BACKUP_CRON_ENABLED", False),
            "backup_download_enabled": getattr(settings, "BACKUP_DOWNLOAD_ENABLED", True),
        }

        # Files on disk for Files tab
        from datetime import datetime
        from pathlib import Path

        backup_path = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
        backup_files = []
        if backup_path.exists():
            for f in sorted(backup_path.glob("db-*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True):
                stat = f.stat()
                backup_files.append(
                    {
                        "filename": f.name,
                        "size": stat.st_size,
                        "modified": datetime.fromtimestamp(stat.st_mtime),
                    }
                )
        context["backup_files"] = backup_files

        return context

    def get(self, request, *args, **kwargs):
        context = self.get_context_data(**kwargs)
        if getattr(request, "htmx", False):
            # If paging the backup history table, return only that partial
            if request.GET.get("page"):
                return TemplateResponse(request, "smallstack/partials/backup_history.html", context)
            return TemplateResponse(request, "smallstack/partials/backup_page_content.html", context)
        return TemplateResponse(request, self.template_name, context)


class BackupDetailView(SuperuserRequiredMixin, TemplateView):
    """Detail page for a single backup record."""

    template_name = "smallstack/backup_detail.html"

    def get_context_data(self, **kwargs):
        from django.shortcuts import get_object_or_404

        context = super().get_context_data(**kwargs)
        record = get_object_or_404(BackupRecord, pk=self.kwargs["pk"])
        context["record"] = record
        context["backup_download_enabled"] = getattr(settings, "BACKUP_DOWNLOAD_ENABLED", True)

        # Build timeline events
        events = []
        events.append(
            {
                "icon": "backup",
                "label": "Backup created",
                "detail": f"{record.get_triggered_by_display()} trigger",
                "timestamp": record.created_at,
                "status": "success" if record.status == "success" else "failed",
            }
        )
        if record.status == "failed":
            events.append(
                {
                    "icon": "error",
                    "label": "Backup failed",
                    "detail": record.error_message or "Unknown error",
                    "timestamp": record.created_at,
                    "status": "failed",
                }
            )
        if record.is_pruned:
            events.append(
                {
                    "icon": "pruned",
                    "label": "File pruned",
                    "detail": "Removed by retention policy",
                    "timestamp": record.pruned_at,
                    "status": "pruned",
                }
            )
        elif record.status == "success" and not record.file_exists:
            events.append(
                {
                    "icon": "warning",
                    "label": "File missing",
                    "detail": "Backup file not found on disk",
                    "timestamp": None,
                    "status": "warning",
                }
            )
        context["events"] = events
        return context


class BackupStatDetailView(SuperuserRequiredMixin, View):
    """Return a partial table of backup records filtered by stat type."""

    def get(self, request, stat):
        from django.utils import timezone

        twenty_four_hours_ago = timezone.now() - timezone.timedelta(hours=24)
        filters = {
            "recent": {"status": "success", "pruned_at__isnull": True, "created_at__gte": twenty_four_hours_ago},
            "success": {"status": "success", "pruned_at__isnull": True},
            "failed": {"status": "failed"},
            "pruned": {"pruned_at__isnull": False},
        }
        qs_filter = filters.get(stat)
        if qs_filter is None:
            raise Http404
        records = BackupRecord.objects.filter(**qs_filter)[:100]
        from django.shortcuts import render

        return render(
            request,
            "smallstack/partials/backup_stat_detail.html",
            {
                "records": records,
                "backup_download_enabled": getattr(settings, "BACKUP_DOWNLOAD_ENABLED", True),
            },
        )


class BackupNowView(SuperuserRequiredMixin, View):
    """Create a backup on persistent storage without downloading."""

    def post(self, request):
        db_info = _get_db_info()
        if not db_info["is_sqlite"]:
            messages.error(request, "Backup is only available for SQLite databases.")
            return redirect("smallstack:backups")

        record = _do_backup(triggered_by="command")
        if record.status == "failed":
            messages.error(request, f"Backup failed: {record.error_message}")
        else:
            messages.success(request, f"Backup created: {record.filename} ({_format_size(record.file_size)})")
        return redirect("smallstack:backups")


class BackupDownloadView(SuperuserRequiredMixin, View):
    """Create a backup and download it immediately."""

    def post(self, request):
        if not getattr(settings, "BACKUP_DOWNLOAD_ENABLED", True):
            return HttpResponseForbidden("Downloads are disabled.")

        db_info = _get_db_info()
        if not db_info["is_sqlite"]:
            messages.error(request, "Backup download is only available for SQLite databases.")
            return redirect("smallstack:backups")

        record = _do_backup(triggered_by="manual")
        if record.status == "failed":
            messages.error(request, f"Backup failed: {record.error_message}")
            return redirect("smallstack:backups")

        from pathlib import Path

        backup_dir = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
        file_path = backup_dir / record.filename

        # Guard existence before opening — a misconfigured retention (keep<1)
        # or a concurrent prune could remove the file between create and read.
        # (Mirrors BackupFileDownloadView's existing check.)
        if not file_path.exists():
            messages.error(request, "Backup file is no longer available.")
            return redirect("smallstack:backups")

        response = FileResponse(open(file_path, "rb"), content_type="application/x-sqlite3")
        response["Content-Disposition"] = f'attachment; filename="{record.filename}"'
        return response


class BackupFileDownloadView(SuperuserRequiredMixin, View):
    """Download an existing backup file by filename."""

    def get(self, request, filename):
        if not getattr(settings, "BACKUP_DOWNLOAD_ENABLED", True):
            return HttpResponseForbidden("Downloads are disabled.")

        from pathlib import Path

        # Prevent path traversal
        if "/" in filename or "\\" in filename or ".." in filename:
            raise Http404

        backup_dir = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
        file_path = backup_dir / filename

        if not file_path.exists():
            raise Http404

        response = FileResponse(open(file_path, "rb"), content_type="application/x-sqlite3")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


def _format_size(size_bytes: int) -> str:
    """Format bytes to human-readable size."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
