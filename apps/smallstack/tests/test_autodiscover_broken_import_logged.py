"""A broken ``mcp_tools.py`` is reported, not mistaken for a missing one.

Evaluation 56 (D5-1): ``autodiscover_app_modules`` swallowed every
``ImportError``, so a tool module with a typo'd model import (or one needing an
uninstalled library) vanished with no log line, though its docstring promises
an error during import is logged. Only the module itself being absent is quiet.
"""

from __future__ import annotations

import importlib
import logging

import pytest

from apps.smallstack import autodiscover

TARGET = "apps.blog.mcp_tools"
real_import = importlib.import_module


def _patched(exc: BaseException):
    def fake(name: str, package: str | None = None):
        if name == TARGET:
            raise exc
        return real_import(name, package)

    return fake


@pytest.mark.parametrize(
    "exc",
    [
        ModuleNotFoundError("No module named 'apps.tickets'", name="apps.tickets"),
        ImportError("cannot import name 'Tikcet' from 'apps.blog.models'"),
    ],
    ids=["missing-dependency", "missing-name"],
)
def test_an_import_error_inside_the_module_is_logged(monkeypatch, caplog, exc):
    monkeypatch.setattr(autodiscover.importlib, "import_module", _patched(exc))
    with caplog.at_level(logging.WARNING, logger="apps.smallstack.autodiscover"):
        imported = autodiscover.autodiscover_app_modules(("mcp_tools",))
    assert TARGET not in imported
    assert any(TARGET in r.getMessage() for r in caplog.records), caplog.text


def test_the_module_itself_missing_stays_quiet(monkeypatch, caplog):
    exc = ModuleNotFoundError(f"No module named {TARGET!r}", name=TARGET)
    monkeypatch.setattr(autodiscover.importlib, "import_module", _patched(exc))
    with caplog.at_level(logging.WARNING, logger="apps.smallstack.autodiscover"):
        autodiscover.autodiscover_app_modules(("mcp_tools",))
    assert not any(TARGET in r.getMessage() for r in caplog.records)
