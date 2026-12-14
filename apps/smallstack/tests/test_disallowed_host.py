"""A Host that isn't in ALLOWED_HOSTS gets 400, not 500, in production (main-review G3-3).

CommonMiddleware raises DisallowedHost before AuthenticationMiddleware has
set ``request.user``; Django then renders the 400 page, whose context
processors read ``request.user`` and failed with AttributeError, so scanners'
bad Host headers became logged 500s. Production settings are import-time
(DEBUG off, the real ALLOWED_HOSTS), so this runs them in a child process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from apps.smallstack import template_hygiene

_PROBE = r"""
import json, django
import config.settings.production as prod
# No collectstatic here: plain static storage instead of the manifest one.
prod.STORAGES = {**prod.STORAGES, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
django.setup()
from django.test import Client
c = Client(raise_request_exception=False)
out = {}
for path in ("/", "/privacy/", "/robots.txt", "/sitemap.xml", "/smallstack/help/"):
    out[path] = c.get(path, HTTP_HOST="evil.example").status_code
out["ok"] = c.get("/robots.txt", HTTP_HOST="localhost").status_code
print(json.dumps(out))
"""


def test_a_foreign_host_gets_400_in_production(tmp_path) -> None:
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.production",
        "SECRET_KEY": "test-" + "x" * 50,
        "ALLOWED_HOSTS": "localhost",
        "DATABASE_PATH": str(tmp_path / "db.sqlite3"),
        "BACKUP_DIR": str(tmp_path / "backups"),
        "LOG_FILE": "",
    }
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=template_hygiene.REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    codes = json.loads(result.stdout.strip().splitlines()[-1])
    assert codes.pop("ok") == 200
    assert codes == dict.fromkeys(codes, 400), codes
