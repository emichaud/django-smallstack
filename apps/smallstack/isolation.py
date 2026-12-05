"""Keep SmallStack's own tests from colliding with a downstream's data.

Every framework test ships to every project built on SmallStack and runs
against that project's test database, which holds what the project's
migrations and post-migrate syncs made: its declared groups, their directory
roles. A framework test that creates a group named "Readers", or declares the
directory role "Service.Admin", then hits a unique constraint
(``auth_group.name``, ``access_managedgroup.directory_role``) the moment the
project has one of its own, and its directory settings (from ``.env``) reroute
the directory tests.

:func:`isolate_from_downstream` undoes that for one test: the directory
settings as SmallStack ships them, every group SmallStack didn't declare
renamed out of the way, and no group carrying a directory role. It writes with
``QuerySet.update`` (no signals, so no access events), inside the test's
transaction, so it is rolled back with the test. The root ``conftest.py`` runs
it before each framework test (tests under ``apps/<framework app>/``), never a
project's own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: The directory settings, as SmallStack ships them.
DIRECTORY_DEFAULTS: dict[str, Any] = {
    "SMALLSTACK_DIRECTORY_ROLE_MAP": {},
    "SMALLSTACK_DIRECTORY_LOCAL_OVERRIDE": False,
    "SMALLSTACK_DIRECTORY_LINK_BY_EMAIL": False,
    "SMALLSTACK_DIRECTORY_GROUP_PREFIX": "",
    "SMALLSTACK_DIRECTORY_PROXY_TRUSTED": False,
    "SMALLSTACK_DIRECTORY_PRINCIPAL_READER": "",
    "SMALLSTACK_DIRECTORY_PROXY_PUBLIC_PATHS": ("/health/", "/static/", "/status/"),
    "SMALLSTACK_DIRECTORY_PROXY_RESYNC_SECONDS": 300,
    "SMALLSTACK_DIRECTORY_HEADER_PROVIDER": "proxy",
    "SMALLSTACK_DIRECTORY_HEADER_SUBJECT": "X-Forwarded-User",
    "SMALLSTACK_DIRECTORY_HEADER_ROLES": "X-Forwarded-Groups",
    "SMALLSTACK_DIRECTORY_HEADER_ROLES_SEPARATOR": ",",
    "SMALLSTACK_DIRECTORY_HEADER_EMAIL": "X-Forwarded-Email",
    "SMALLSTACK_DIRECTORY_HEADER_NAME": "",
}


def is_framework_test(path: Path, rootdir: Path) -> bool:
    """Whether the test file at ``path`` is one of SmallStack's
    (``apps/<framework app>/…``), not the project's own."""
    from apps.smallstack.template_hygiene import FRAMEWORK_APPS

    try:
        parts = path.resolve().relative_to(rootdir.resolve()).parts
    except ValueError:
        return False
    return len(parts) > 2 and parts[0] == "apps" and parts[1] in FRAMEWORK_APPS


def isolate_from_downstream(settings: Any, *, db: bool) -> None:
    """Start a framework test from SmallStack's defaults; see the module
    docstring. ``settings`` is pytest-django's fixture (restored after the
    test); with ``db`` the groups are handled too."""
    for name, value in DIRECTORY_DEFAULTS.items():
        setattr(settings, name, value)
    if not db:
        return
    from django.contrib.auth.models import Group
    from django.db.models import CharField, Value
    from django.db.models.functions import Cast, Concat

    from apps.access.models import ManagedGroup
    from apps.smallstack.template_hygiene import FRAMEWORK_APPS

    ours = ManagedGroup.objects.filter(source=ManagedGroup.Source.CODE, app_label__in=FRAMEWORK_APPS)
    Group.objects.exclude(pk__in=ours.values("group_id")).update(
        name=Concat(Value("downstream group #"), Cast("pk", output_field=CharField()))
    )
    ManagedGroup.objects.filter(directory_role__isnull=False).update(directory_role=None, grants_staff=False)
