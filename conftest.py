"""Project-root pytest configuration.

Ensures the MCP test-only Widget + Gadget tables exist for every test
session. They live as managed=False models in apps/mcp/tests/models.py so
production migrations don't touch them — schema_editor adds them at
session start and they vanish when the in-memory SQLite test DB is torn
down. Without this, Explorer's iteration of CRUDView._registry would hit
the test-only tables and fail with "no such table" for any tests outside
apps/mcp/.

Also restores the MCP tool registries after every test
(``isolated_tool_registry``): several suites wipe them with
``clear_registry_for_tests()`` to test registration in isolation, and
without the restore any later test asserting "my app's tools are
registered" passes or fails on file order alone — green in the default
alphabetical run, red when a subset of suites is run in another order.

And restores ``CRUDView._registry`` after every test (``_restore_crud_registry``):
a CRUDView subclass registers itself for its model the moment it is defined
(``__init_subclass__``, first wins), so a throwaway CRUDView a test defines for
a model with no real one — ``BackupRecord`` — used to stay registered for the
rest of the session. Datasets link rows through that registry, so every later
backups row lost its link and the calendar's point-events test failed on file
order alone.

And starts each of SmallStack's own tests from SmallStack's defaults
(``_isolate_framework_tests``): a project's test database holds its own
groups and directory roles, and a framework test creating a "Readers" group
or declaring "Service.Admin" hit a unique constraint once the project had
one. See ``apps/smallstack/isolation.py``; a project's own tests are left
alone.

Any FK on these models MUST be db_constraint=False: flush for
transaction=True tests doesn't truncate unmanaged tables, and Postgres
refuses to TRUNCATE a table (accounts_user) that a real FK references —
which failed every transaction=True teardown on Postgres and leaked rows
into later tests. test_testonly_tables.py pins this.
"""

import threading

import pytest
from django.core.servers.basehttp import ThreadedWSGIServer
from django.db import connection
from django.test.testcases import LiveServerThread, TransactionTestCase


class _OneRequestAtATime(ThreadedWSGIServer):
    """``live_server`` that runs one request's view at a time.

    The test database is SQLite in memory, so Django hands every request thread
    the test thread's own connection (``connections_override``). A page loading
    its lazy cards sends several requests at once, and their queries then
    interleave on that one connection: an ``UPDATE`` beside another thread's
    unfinished ``SELECT`` is "database table is locked", and a request can read
    the session row as missing and be sent to the login page. That made the
    browser tests (``-m ui``) fail now and then, in setup and teardown alike.
    Requests still arrive on their own threads (a browser's idle keep-alive
    connection blocks nothing); only the application call is serialised. The
    test's own database work waits for the page to go quiet (see
    ``apps/smallstack/tests/browser_support.py``, ``Quiet``).
    """

    def set_app(self, application):  # noqa: ANN001, ANN201 — wsgiref's signature
        def one_at_a_time(environ, start_response):  # noqa: ANN001, ANN202
            with _LIVE_DB_LOCK:
                return application(environ, start_response)

        super().set_app(one_at_a_time)


#: Held by a live-server request while its view runs, and by a transactional
#: test's database setup and flush: a browser request still running when a test
#: ends (a lazy card, a fetch the page fired as it closed) used to meet the flush
#: on the shared connection ("database table is locked"), leaving rows behind for
#: the next test's setup (a UNIQUE failure) — seen in the condition-builder
#: browser module under `make ui-test -n 4`.
_LIVE_DB_LOCK = threading.Lock()


def _with_live_db_lock(name: str) -> None:
    """Wrap TransactionTestCase.<name> (a classmethod or a method) in the lock."""
    raw = TransactionTestCase.__dict__[name]
    inner = raw.__func__ if isinstance(raw, classmethod) else raw

    def locked(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        with _LIVE_DB_LOCK:
            return inner(*args, **kwargs)

    setattr(TransactionTestCase, name, classmethod(locked) if isinstance(raw, classmethod) else locked)


# Before any live_server starts (pytest-django builds it from this class).
LiveServerThread.server_class = _OneRequestAtATime
_with_live_db_lock("_fixture_setup")
_with_live_db_lock("_fixture_teardown")


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):  # noqa: PT004
    from apps.mcp.tests.models import Gadget, Widget

    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            for model in (Widget, Gadget):
                try:
                    editor.create_model(model)
                except Exception:
                    pass


@pytest.fixture(autouse=True)
def _restore_mcp_tool_registry():
    """Put the startup MCP tool registrations back after each test.

    Tests are free to call ``clear_registry_for_tests()`` or poke
    ``TOOL_REGISTRY`` directly; whatever they do is undone here, so no test
    depends on which files ran before it.
    """
    from apps.mcp.server import isolated_tool_registry

    with isolated_tool_registry():
        yield


@pytest.fixture(autouse=True)
def _restore_dataset_registry():
    """Undo whatever a test registered with ``@dataset`` or ``add_resolver``.

    A dataset declared inside a test (``@dataset("t_domain_people")``) used to
    stay registered for every later test on the same xdist worker, so a test
    that lists datasets saw it or not depending on test order. Its
    ``query_dataset_<key>`` tool is undone by ``_restore_mcp_tool_registry``.
    """
    from apps.datasets import registry

    datasets = dict(registry._dataset_registry)
    resolvers = list(registry._resolvers)
    yield
    if registry._dataset_registry != datasets:
        registry._dataset_registry.clear()
        registry._dataset_registry.update(datasets)
    if registry._resolvers != resolvers:
        registry._resolvers[:] = resolvers


@pytest.fixture(scope="session")
def _crud_views_loaded():
    """Import every real CRUDView before any test snapshots the registry, by
    loading the URLconf (it imports every app's views). Otherwise a views
    module first imported *during* a test would register its classes inside
    that test's snapshot and be rolled back with the test's own."""
    from django.urls import get_resolver

    get_resolver().url_patterns  # noqa: B018 — the import side effect is the point


@pytest.fixture(autouse=True)
def _restore_crud_registry(_crud_views_loaded):
    """Undo whatever a test registered in ``CRUDView._registry``."""
    from apps.smallstack.crud import CRUDView

    before = dict(CRUDView._registry)
    yield
    if CRUDView._registry != before:
        CRUDView._registry.clear()
        CRUDView._registry.update(before)


@pytest.fixture(autouse=True)
def _isolate_framework_tests(request, settings):
    """Before each SmallStack test (not the project's own): the directory
    settings as shipped, the project's groups renamed out of the way, no
    directory roles. Rolled back with the test."""
    from apps.smallstack.isolation import is_framework_test, isolate_from_downstream

    if not is_framework_test(request.node.path, request.config.rootpath):
        yield
        return
    uses_db = bool(request.node.get_closest_marker("django_db")) or bool(
        {"db", "transactional_db"} & set(request.fixturenames)
    )
    if uses_db:
        request.getfixturevalue("db")
    isolate_from_downstream(settings, db=uses_db)
    yield


# ---------------------------------------------------------------------------
# MCP outputSchema coverage: which schema'd tools did this run actually prove?
# ---------------------------------------------------------------------------
#
# Under MCP_VALIDATE_OUTPUT_SCHEMAS (test settings) every call to a tool with an
# outputSchema checks the result against it (apps.mcp.server._validating). A
# schema no test calls is a promise nobody checked, and a client that validates
# rejects the tool's results if it is wrong. `pytest --mcp-schema-coverage`
# lists those tools after a run (meaningful on the full suite).


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--mcp-schema-coverage",
        action="store_true",
        default=False,
        help="List MCP tools with an outputSchema that no test called.",
    )


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:  # type: ignore[no-untyped-def]
    if not config.getoption("--mcp-schema-coverage"):
        return
    from apps.mcp.server import TOOL_REGISTRY, VALIDATED_TOOLS

    schemad = sorted(n for n, t in TOOL_REGISTRY.items() if t.output_schema)
    unproven = [n for n in schemad if n not in VALIDATED_TOOLS]
    terminalreporter.section("MCP outputSchema coverage")
    terminalreporter.write_line(f"{len(schemad) - len(unproven)} of {len(schemad)} schema'd tools called by a test")
    for name in unproven:
        terminalreporter.write_line(f"  not called: {name}")
