"""A manage.py command in development prints no DEBUG start-up lines (LOG-6, V3-8).

Development logs ``apps`` at DEBUG, so a debug line written while the project
starts (each webhooks seam registering itself) printed on every ``manage.py``
command, ahead of its own output. Settings are import-time, so this runs
``check`` with the development settings in a child process, on a migrated
database: before the first ``migrate`` the access check says, at debug, that
it skipped the Access page's roles (test_eval48_e001_page_roles keeps that).
"""

from __future__ import annotations

import os
import subprocess
import sys

from apps.smallstack import template_hygiene

_PROBE = r"""
import sys, django
import config.settings.development as dev
dev.DATABASES = {"default": {**dev.DATABASES["default"], "NAME": sys.argv[1]}}
django.setup()
from django.core.management import call_command
call_command(sys.argv[2], verbosity=0)
"""


def test_check_in_development_prints_no_debug_lines(tmp_path) -> None:
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.development",
        "SECRET_KEY": "test-" + "x" * 50,
        "TELEMETRY_LOG_CAPTURE_ENABLED": "False",
    }
    def run(command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", _PROBE, str(tmp_path / "db.sqlite3"), command],
            cwd=template_hygiene.REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )

    migrated = run("migrate")
    assert migrated.returncode == 0, migrated.stderr[-3000:]
    result = run("check")
    assert result.returncode == 0, result.stderr[-3000:]
    debug = [line for line in (result.stdout + result.stderr).splitlines() if " DEBUG " in line]
    assert debug == [], "\n".join(debug)
