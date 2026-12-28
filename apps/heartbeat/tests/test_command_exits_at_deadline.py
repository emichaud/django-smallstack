"""``manage.py heartbeat`` ends at its run deadline even when a probe hangs
(evaluation 56, REF24). The probe pool's threads were ThreadPoolExecutor
workers, which the interpreter joins at exit, so an abandoned probe held the
process open until it returned. Run in a subprocess: only a real interpreter
exit shows it."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

SCRIPT = textwrap.dedent(
    """
    import os, time
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.test"
    import django
    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    from apps.heartbeat import services
    from apps.heartbeat.management.commands import heartbeat as command
    from apps.smallstack import monitors as registry
    from apps.smallstack.monitors import CheckResult, Monitor

    settings.HEARTBEAT_RUN_DEADLINE_SECONDS = 1

    class Hangs(Monitor):
        concurrent_check = True

        def check(self):
            time.sleep(60)
            return CheckResult.up()

    mons = [Hangs(key="hang_a", service="s"), Hangs(key="hang_b", service="s")]
    registry.get_monitors = lambda service=None: mons
    # No tables in this throwaway process: the record and prune are not under test.
    services._record = lambda monitor, minute, probe: {"status": probe[0], "note": probe[2]}
    command.prune_old_heartbeats = lambda: 0
    call_command("heartbeat")
    print("RETURNED", flush=True)
    """
)


def test_the_command_exits_at_the_deadline_with_a_probe_still_hanging() -> None:
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"}
    env.pop("TEST_DB", None)
    started = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True, timeout=45
    )
    elapsed = time.monotonic() - started
    assert proc.returncode == 0, proc.stderr
    assert "RETURNED" in proc.stdout
    assert "hang_a: FAIL" in proc.stderr and "deadline" in proc.stderr
    assert elapsed < 20, f"the process stayed open {elapsed:.1f}s after a 1s deadline"
