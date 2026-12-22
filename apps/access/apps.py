from typing import Any

from django.apps import AppConfig


class AccessConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.access"
    label = "access"
    verbose_name = "Access"

    def ready(self) -> None:
        from django.db.models.signals import post_migrate
        from django.utils.module_loading import autodiscover_modules

        from apps.smallstack import dashboard
        from apps.smallstack.navigation import nav

        from . import cadence, checks, signals, system_checks, view_as  # noqa: F401  — receivers, findings, system checks
        from .dashboard_widgets import AccessReviewWidget, AccessWidget

        # Groups, findings and evidence sheets apps declare:
        # apps/<app>/groups.py, access_checks.py and access_evidence.py.
        autodiscover_modules("groups", "access_checks", "access_evidence")
        post_migrate.connect(_sync_groups_after_migrate, dispatch_uid="access_sync_groups")
        # The access.review.signed webhook event, in the endpoint picker.
        cadence.register_event()
        # The log's access events (who was added to which group) read as the
        # Access pages do: with accounts.view_user (G5-2/c1149).
        from django.apps import apps as global_apps

        if global_apps.is_installed("apps.telemetry"):
            from apps.telemetry.queries import restrict_logger

            restrict_logger("apps.access", _can_read_access)
        # The request log records paths for every staff account to read; the
        # access API's name the user, the group and the permission, so those
        # segments are redacted as it records them (G1-4): the access events
        # above keep who and what.
        # The same paths in log lines (Django's "Not Found: …", the access log)
        # are redacted from the routes themselves (C4-7).
        from apps.smallstack.redaction import redact_route_params

        from .api_urls import urlpatterns as api_routes

        redact_route_params("/api/access/", ("user", "group", "perm"), [str(p.pattern) for p in api_routes])

        nav.register(
            section="admin",
            label="Access",
            url_name="access:index",
            icon_svg=(
                '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor">'
                '<path d="M12 1 3 5v6c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V5l-9-4zm-2 16-4-4 '
                '1.41-1.41L10 14.17l6.59-6.59L18 9l-8 8z"/></svg>'
            ),
            staff_required=True,
            # Reading access needs accounts.view_user; hide a link that would 403.
            visible=lambda request: _can_read_access(request.user),
            order=5,
        )
        dashboard.register(AccessWidget())
        dashboard.register(AccessReviewWidget())


def _can_read_access(user: Any) -> bool:
    from .services import can_read_access

    return can_read_access(user)


def _access_migrated(using: str) -> bool:
    """Whether every access migration is applied on ``using``."""
    from django.db import connections
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connections[using])
    leaves = [node for node in executor.loader.graph.leaf_nodes() if node[0] == "access"]
    return not executor.migration_plan(leaves)


def _sync_groups_after_migrate(sender: Any, **kwargs: Any) -> None:
    """Once per migrate (this app's own signal, when every table exists):
    create and update the groups apps declare. Never fails a migrate.

    Django creates each app's permissions in that app's own ``post_migrate``,
    in ``INSTALLED_APPS`` order, so on a first migrate the apps after this one
    (and, depending on receiver order, some before) have none yet. Create
    every app's content types and permissions first (both are idempotent), so
    a declared group gets everything it names on the deploy that adds it."""
    if getattr(sender, "label", "") != "access":
        return
    from django.conf import settings

    if not getattr(settings, "SMALLSTACK_ACCESS_GROUPS_SYNC", True):
        return
    import logging

    from django.apps import apps as global_apps
    from django.contrib.auth.management import create_permissions
    from django.contrib.contenttypes.management import create_contenttypes

    from .registry import sync_groups

    using = kwargs.get("using", "default")
    if not _access_migrated(using):
        # A rollback (migrate access 0006) or a partial migrate: the models are
        # ahead of the tables, so the sync would fail on a missing column (L-4).
        logging.getLogger(__name__).info("access: group sync skipped, access migrations not at their latest")
        return
    try:
        for app_config in global_apps.get_app_configs():
            create_contenttypes(app_config, verbosity=0, using=using)
            create_permissions(app_config, verbosity=0, using=using)
        summary = sync_groups()
    except Exception:
        logging.getLogger(__name__).exception("access: group sync after migrate failed")
        return
    # Changes an operator should see in migrate's own output, not only the log.
    if kwargs.get("verbosity", 1):
        for name, role in summary["released_roles"].items():
            print(f"  Access: group {name!r} gave directory role {role!r} to a declaration; it is local again.")
        for name in summary["adopted"]:
            print(f"  Access: the declaration of {name!r} took over the existing group of that name.")
        for name, names in summary["ambiguous"].items():
            print(
                f"  Access: group {name!r} is declared, but {len(names)} existing groups match it "
                f"({', '.join(repr(n) for n in names)}); none was adopted until a person renames all but one "
                "(access.W003)."
            )
        for name, names in summary["lookalike"].items():
            several = len(names) > 1  # the verb agrees, as in the log line and access.W004 (G4-7)
            print(
                f"  Access: group {name!r} is declared, but existing group{'s' if several else ''} "
                f"{', '.join(repr(n) for n in names)} only look{'' if several else 's'} like it; "
                "none was adopted and the declared group was not made until a person renames one (access.W004)."
            )
        for name, other in summary["role_clashes"].items():
            print(
                f"  Access: group {name!r} declares a directory role that group {other!r} carries (set on the Access "
                "pages); left as it was until a person settles it (access.E001)."
            )
