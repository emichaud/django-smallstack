"""Two connections opening a brand-new SQLite file at once both get in (OPS48).

``make setup`` failed now and then with "database is locked" on a fresh clone:
the first ``migrate`` opens the new file while the log writer
(``apps.telemetry``) opens it on its own connection, and both run
``SQLITE_OPTIONS``'s ``PRAGMA journal_mode=WAL``. Without the retrying
connection class (``config/settings/_sqlite.py``) SQLite refuses one of them at
once, whatever the timeout; this drives Django's own connection path, three
connections at a time, on many new files.
"""

from __future__ import annotations

import threading
from pathlib import Path

from django.db.backends.sqlite3.base import DatabaseWrapper

from config.settings.base import SQLITE_OPTIONS

# Unfixed, roughly one new file in ten refuses a connection; 150 makes a pass by luck unlikely.
TRIES = 150


def _open_together(path: Path, n: int = 3) -> list[str]:
    barrier = threading.Barrier(n)
    problems: list[str] = []

    def connect() -> None:
        wrapper = DatabaseWrapper({"NAME": str(path), "OPTIONS": dict(SQLITE_OPTIONS)}, alias="ops48")
        params = wrapper.get_connection_params()
        barrier.wait()
        try:
            conn = wrapper.get_new_connection(params)  # runs init_command, as every Django connection does
        except Exception as exc:  # noqa: BLE001 — the failure under test
            problems.append(str(exc))
            return
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if mode != "wal":
                problems.append(f"journal_mode {mode}")
        finally:
            conn.close()

    threads = [threading.Thread(target=connect) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return problems


def test_first_connections_to_a_new_file_all_switch_to_wal(tmp_path: Path) -> None:
    failures = {}
    for i in range(TRIES):
        problems = _open_together(tmp_path / f"new-{i}.sqlite3")
        if problems:
            failures[i] = problems
    assert not failures, f"{len(failures)} of {TRIES} new files refused a first connection: {failures}"
