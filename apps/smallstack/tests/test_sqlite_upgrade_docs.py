"""A project with its own ``SQLITE_OPTIONS`` is told how to add the connection
class, with an import that works (evaluation 55, G2-5).

OPS48's fix is a new ``"factory"`` key; a downstream copy of the options keeps
the "database is locked" race until it adds it, so UPGRADING.md's v0.40.0 section
carries the step with the full import, and the skills' snippets show where
``SQLiteConnection`` comes from.
"""

from __future__ import annotations

import importlib
import re

from apps.smallstack import template_hygiene

ROOT = template_hygiene.REPO_ROOT
IMPORT = "from config.settings._sqlite import SQLiteConnection"


def test_upgrading_gives_the_import_and_the_key() -> None:
    # The v0.40.0 section, not the top one: a later release's section goes above it.
    sections = re.split(r"^## ", (ROOT / "UPGRADING.md").read_text(encoding="utf-8"), flags=re.M)[1:]
    [section] = [s for s in sections if s.startswith("v0.40.0 ")]
    assert IMPORT in section
    assert '"factory": SQLiteConnection' in section


def test_the_import_it_gives_works() -> None:
    module, _, name = IMPORT.removeprefix("from ").partition(" import ")
    assert getattr(importlib.import_module(module), name).__name__ == "SQLiteConnection"


def test_the_skill_snippets_say_where_it_comes_from() -> None:
    for path in ("docs/skills/database.md", "docs/skills/settings.md"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert '"factory": SQLiteConnection' in text and "import SQLiteConnection" in text, path
