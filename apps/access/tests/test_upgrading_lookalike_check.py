"""C4-8 (follow-up to G1-1): UPGRADING's check for look-alike group pairs
grouped by one key (``group_name_key``), so it missed pairs only another key
joins: Greek ``να`` (small nu reads as v) beside Latin ``va``. The snippet now
calls the code's own rule; this runs the snippet as UPGRADING.md prints it."""

from __future__ import annotations

import contextlib
import io
import re
import textwrap

import pytest
from django.contrib.auth.models import Group

from apps.smallstack import template_hygiene

pytestmark = pytest.mark.django_db


def _snippet() -> str:
    text = (template_hygiene.REPO_ROOT / "UPGRADING.md").read_text(encoding="utf-8")
    entry = text.split("**A group name in another alphabet that reads as an existing one is taken.**", 1)[1]
    return textwrap.dedent(re.search(r"```python\n(.*?)```", entry, re.S).group(1))


def test_the_upgrading_snippet_finds_every_pair_the_rule_refuses():
    # Made directly, as pairs made before the rule existed are.
    for name in ["va", "να", "TOP", "тор", "ops", "OPS", "cop", "мир", "Москва"]:
        Group.objects.create(name=name)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(_snippet(), {})  # noqa: S102 - the doc's own code
    found = eval(out.getvalue())  # noqa: S307 - a printed list of lists of names
    assert sorted(map(sorted, found)) == [["OPS", "ops"], ["TOP", "тор"], ["va", "να"]]
