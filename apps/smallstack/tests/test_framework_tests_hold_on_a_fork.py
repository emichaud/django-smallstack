"""The framework's tests don't read the project's home page.

A project's ``/`` is its own (``apps/website``): its own view, or a redirect
to its dashboard or sign-in. A framework test that has the test client read
``/`` for the footer, the top bar or "any page" fails there though the feature
works, which teaches a fork to skip it (main-review T1-2: nine such tests
after 0.36.2 had fixed the first batch). Read a page the framework owns
(``reverse("profile")``, ``reverse("login")``) or render its base template
(``html_support.render_page``). ``apps/website`` and ``apps/showcase`` are the
project's and test its pages as they like.
"""

from __future__ import annotations

import re
from pathlib import Path

_APPS = Path(__file__).resolve().parents[2]
_PROJECT_APPS = {"website", "showcase"}
_HOME = re.compile(r"""\b\w*client\w*\.(?:get|head|post)\(\s*f?["']/(?:\?[^"']*)?["']""", re.I)


def test_no_framework_test_requests_the_home_page() -> None:
    offenders = []
    for path in sorted(_APPS.glob("*/tests/**/*.py")):
        if path.relative_to(_APPS).parts[0] in _PROJECT_APPS:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _HOME.search(line):
                offenders.append(f"apps/{path.relative_to(_APPS)}:{number}: {line.strip()}")
    assert not offenders, (
        "a project's / may redirect: read a framework page or render_page() instead:\n" + "\n".join(offenders)
    )
