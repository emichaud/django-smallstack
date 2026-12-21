"""Every *Upgrading* line of the newest CHANGELOG section has its entry in
UPGRADING.md (main-review G1-5).

The CHANGELOG's Upgrading list is the brief; UPGRADING.md's top section gives
each its who-is-affected and migration, under the same bold lead. An entry
added to one and not the other (the MCP ``forbidden`` → ``not_permitted``
rename, merged after UPGRADING was written) fails here.
"""

from __future__ import annotations

import re

from apps.smallstack import template_hygiene

ROOT = template_hygiene.REPO_ROOT
_LEAD = re.compile(r"^\*\*(.+?)\*\*", re.S)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".:,;").lower()


def _newest_upgrading_leads() -> tuple[str, list[str]]:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = re.split(r"^## \[", changelog, flags=re.M)[1:]
    newest = sections[0]
    title = newest.split("]", 1)[0]
    match = re.search(r"^### Upgrading[^\n]*\n(.*?)(?=^### |\Z)", newest, re.S | re.M)
    if not match:
        return title, []
    bullets = re.findall(r"^- (.*)$", match.group(1), re.M)
    return title, [_norm(m.group(1)) for b in bullets if (m := _LEAD.match(b))]


def test_each_upgrading_line_has_its_entry_in_upgrading_md() -> None:
    title, leads = _newest_upgrading_leads()
    if not leads:
        return  # nothing to migrate in this release
    upgrading = (ROOT / "UPGRADING.md").read_text(encoding="utf-8")
    top = re.split(r"^## ", upgrading, flags=re.M)[1]
    assert title.lower().lstrip("v") in top.split("\n", 1)[0].lower(), (
        f"UPGRADING.md's top section isn't {title}: {top.splitlines()[0]}"
    )
    entries = {_norm(lead) for lead in re.findall(r"^\*\*(.+?)\*\*$", top, re.M)}
    missing = [lead for lead in leads if lead not in entries]
    assert not missing, f"CHANGELOG [{title}] Upgrading lines without an UPGRADING.md entry: {missing}"
