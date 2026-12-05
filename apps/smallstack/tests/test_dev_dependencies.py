"""A plain ``uv sync`` keeps the tools ``make lint`` and ``make test`` run.

The dev tools were only an extra, so a bare ``uv sync`` (the command people
type) pruned ruff, mypy and pytest and ``make check`` failed with "Failed to
spawn: ruff". uv installs the ``dev`` dependency group by default; the same
tools stay in the ``dev`` extra so ``uv sync --extra dev`` keeps working.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from django.conf import settings

#: What ``make lint`` and ``make test`` spawn or import.
TOOLS = {"ruff", "mypy", "django-stubs", "pytest", "pytest-django", "pytest-cov"}


def _names(requirements: list[str]) -> set[str]:
    return {re.split(r"[\s<>=!~;\[]", r, maxsplit=1)[0].lower() for r in requirements}


def _pyproject() -> dict:
    return tomllib.loads((Path(settings.BASE_DIR) / "pyproject.toml").read_text())


def test_the_default_dev_group_carries_the_tools():
    group = _pyproject().get("dependency-groups", {}).get("dev", [])
    missing = TOOLS - _names([r for r in group if isinstance(r, str)])
    assert not missing, f"[dependency-groups] dev lacks {sorted(missing)}: a plain `uv sync` would remove them"


def test_the_dev_extra_still_carries_them():
    extra = _pyproject().get("project", {}).get("optional-dependencies", {}).get("dev", [])
    assert not TOOLS - _names(extra), "`uv sync --extra dev` would no longer install the dev tools"
