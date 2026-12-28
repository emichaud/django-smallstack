"""D1-1 (evaluation 56): every ``NAME = config("NAME", …)`` line the settings skill shows
is one a settings file really has, so a value set in ``.env`` takes effect.

The skill showed the login-token settings (and the API prefix / register switch)
as read from the environment; no settings file read them, so ``.env`` values were
silently ignored.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG_LINE = re.compile(r'^\s*([A-Z][A-Z0-9_]+)\s*=\s*config\(\s*"([A-Z0-9_]+)"', re.M)


def _settings_source() -> str:
    return "".join(p.read_text() for p in (ROOT / "config" / "settings").glob("*.py"))


def test_every_config_line_in_the_settings_skill_exists():
    doc = (ROOT / "docs" / "skills" / "settings.md").read_text()
    shown = CONFIG_LINE.findall(doc)
    assert len(shown) > 30
    source = _settings_source()
    missing = [env for _, env in shown if not re.search(r'config\(\s*"' + env + '"', source)]
    assert missing == [], f"settings.md shows these as read from .env, but no settings file reads them: {missing}"


def test_login_token_settings_come_from_the_environment():
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.test",
        "SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS": "2",
        "SMALLSTACK_LOGIN_TOKEN_MAX_HOURS": "5",
        "SMALLSTACK_LOGIN_TOKENS_PER_USER": "3",
        "SMALLSTACK_API_REGISTER_ENABLED": "True",
    }
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(s.SMALLSTACK_LOGIN_TOKEN_EXPIRY_HOURS, s.SMALLSTACK_LOGIN_TOKEN_MAX_HOURS, "
        "s.SMALLSTACK_LOGIN_TOKENS_PER_USER, s.SMALLSTACK_API_REGISTER_ENABLED, s.SMALLSTACK_API_PREFIX)"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["2", "5", "3", "True", "api/"]
