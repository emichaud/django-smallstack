"""The SQLite connection class behind ``SQLITE_OPTIONS`` (``"factory"``).

``PRAGMA journal_mode=WAL`` (``SQLITE_OPTIONS["init_command"]``) is a no-op on
a database that is already in WAL mode, which it stays once switched. The one
switch, on a brand-new file, needs an exclusive lock, and when a second
connection opens the same new file at that moment SQLite answers "database is
locked" at once: both hold a shared lock and want the exclusive one, so waiting
could deadlock and the ``timeout`` (the busy handler) is never consulted.

Every process has that second connection: the database log writer
(``apps.telemetry.handlers``) starts in ``ready()`` and reads the capture
window on its own connection while the main thread runs the command. So the
first ``migrate`` of a fresh clone (``make setup``) failed now and then with
"database is locked" (OPS48), as could two processes started together on a new
file (``make services``). This class retries the switch until the other
connection's switch is done, within the same budget as ``timeout``.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

# Seconds to keep retrying the journal-mode switch; SQLITE_OPTIONS["timeout"].
WAL_SWITCH_TIMEOUT = 5.0


class SQLiteConnection(sqlite3.Connection):
    def execute(self, sql: str, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        if not sql.lstrip().lower().startswith("pragma journal_mode"):
            return super().execute(sql, *args, **kwargs)
        deadline = time.monotonic() + WAL_SWITCH_TIMEOUT
        while True:
            try:
                return super().execute(sql, *args, **kwargs)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
