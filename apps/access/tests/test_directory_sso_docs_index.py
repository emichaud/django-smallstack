"""The skills index describes directory-sso as it is now: provider-neutral
(Test Lab evaluation 48, G3-3). An agent picks a skill from this one line."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings

README = Path(settings.BASE_DIR) / "docs" / "skills" / "README.md"
HELP = Path(settings.BASE_DIR) / "apps" / "smallstack" / "docs" / "access-control.md"


def _row() -> str:
    (row,) = [line for line in README.read_text().splitlines() if line.startswith("| [directory-sso.md]")]
    return row


def test_the_index_row_names_the_provider_neutral_entry_points():
    row = _row()
    for symbol in ("TrustedProxyMiddleware", "reader", "sign_in_or_refuse", "link_identity", "subject"):
        assert symbol in row, symbol
    assert "--provider entra" not in row


def test_the_help_page_names_the_source_by_provider():
    text = HELP.read_text()
    assert "recorded as made by `directory:<provider>`" in text
