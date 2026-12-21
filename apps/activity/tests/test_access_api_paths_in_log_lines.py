"""C4-7 (follow-up to G1-4): the request log stored the access API's paths
redacted, but the same path reached staff through log lines: Django's
``Not Found: /smallstack/api/access/users/<user>/groups/<group>/`` (a 404 for
an unknown user or group) in the log capture the log viewer reads, the JSON and
text console lines, gunicorn's access log, and runserver's ``django.server``
line. The access app now registers its routes, and every redactor reads them."""

from __future__ import annotations

import importlib
import logging

import pytest
from django.contrib.auth import get_user_model

from apps.smallstack.gunicorn_logging import redact_atom
from apps.smallstack.logging import JSONFormatter, TextFormatter
from apps.smallstack.redaction import redact_path, redact_text
from apps.smallstack.tests.agent_client import Agent
from apps.telemetry.handlers import DatabaseLogHandler

pytestmark = pytest.mark.django_db

PATH = "/smallstack/api/access/users/c4_secret_user/groups/c4-secret-team/"
SAFE = "/smallstack/api/access/users/***/groups/***/"


class _Keep(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def not_found_record():
    root = get_user_model().objects.create_superuser("c4-root", "c4@example.com", "pw-123456")
    logger, keep = logging.getLogger("django.request"), _Keep()
    disabled, logger.disabled = logger.disabled, False  # test settings turn logging off
    logger.addHandler(keep)
    try:
        resp = Agent(root, access_level="auth").rest("PUT", PATH)
    finally:
        logger.removeHandler(keep)
        logger.disabled = disabled
    assert resp.status_code == 404
    record = next(r for r in keep.records if "Not Found" in r.getMessage())
    assert "c4-secret-team" in record.getMessage()  # the raw record carries it; every sink must not
    return record


def test_the_log_capture_row_is_redacted(not_found_record):
    row = DatabaseLogHandler(start_worker=False)._to_row(not_found_record)
    assert SAFE in row["message"]
    assert "c4-secret-team" not in row["message"] and "c4_secret_user" not in str(row["extra"])


def test_the_console_lines_are_redacted(not_found_record):
    for formatter in (JSONFormatter(), TextFormatter("{name} {message}", style="{")):
        line = formatter.format(not_found_record)
        assert "c4-secret-team" not in line and "c4_secret_user" not in line, type(formatter).__name__


def test_the_gunicorn_access_line_and_an_unrouted_path_are_redacted():
    assert redact_atom("U", PATH) == SAFE
    assert redact_atom("r", f"PUT {PATH} HTTP/1.1") == f"PUT {SAFE} HTTP/1.1"
    assert redact_path(PATH) == SAFE  # recorded without its route
    mounted = PATH.replace("/smallstack/", "/tools/")
    assert redact_text(f"Not Found: {mounted}") == f"Not Found: {SAFE.replace('/smallstack/', '/tools/')}"
    perm = "/smallstack/api/access/groups/c4-secret-team/permissions/accounts.view_user/"
    assert redact_text(perm) == "/smallstack/api/access/groups/***/permissions/***/"


def test_other_paths_are_untouched():
    for text in ("/smallstack/api/access/users/", "/smallstack/api/access/reviews/7/", "/x/users/bob/groups/y/"):
        assert redact_text(text) == text


def test_runserver_lines_go_through_the_redacting_console_handler():
    dev = importlib.import_module("config.settings.development")
    server = dev.LOGGING["loggers"]["django.server"]
    assert server["handlers"] == ["console"] and server["propagate"] is False
    formatter = dev.LOGGING["handlers"][server["handlers"][0]]["formatter"]
    assert dev.LOGGING["formatters"][formatter]["()"] == "apps.smallstack.logging.TextFormatter"
