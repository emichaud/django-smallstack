"""The shipped gunicorn.conf leaves out the ``Server: gunicorn`` header (main-review T1-10).

Runs the config in a child process (it patches gunicorn) and builds the status
line and default headers through gunicorn's own ``Response``.
"""

from __future__ import annotations

import json
import subprocess
import sys

from apps.smallstack import template_hygiene

CONF = template_hygiene.REPO_ROOT / "gunicorn.conf"

_PROBE = r"""
import json, runpy, sys
runpy.run_path(sys.argv[1])
from gunicorn.http.wsgi import Response

class Req:
    version = (1, 1)
    def should_close(self):
        return False

resp = Response(Req(), None, None)
resp.status = "200 OK"
resp.response_length = 2
print(json.dumps([h.split(":")[0] for h in resp.default_headers()]))
"""


def _default_headers(env: dict[str, str] | None = None) -> list[str]:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(CONF)], capture_output=True, text=True, timeout=60, env=env
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_gunicorn_sends_no_server_header() -> None:
    headers = _default_headers()
    assert headers[0].startswith("HTTP/1.1 200 OK")
    assert "Date" in headers and "Connection" in headers
    assert "Server" not in headers


def test_the_server_header_can_be_kept() -> None:
    import os

    assert "Server" in _default_headers({**os.environ, "GUNICORN_SERVER_HEADER": "1"})


def _workers(env: dict[str, str]) -> int:
    import os

    probe = "import json, runpy, sys; print(json.dumps(runpy.run_path(sys.argv[1])['workers']))"
    full = {k: v for k, v in os.environ.items() if k != "WEB_CONCURRENCY"} | env
    result = subprocess.run(
        [sys.executable, "-c", probe, str(CONF)], capture_output=True, text=True, timeout=60, env=full
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_one_worker_unless_web_concurrency_says_otherwise() -> None:
    """Not hard-coded: a deploy sets WEB_CONCURRENCY (gunicorn's own name) in
    its env and gets that many workers without editing gunicorn.conf."""
    assert _workers({}) == 1
    assert _workers({"WEB_CONCURRENCY": "3"}) == 3
    assert _workers({"WEB_CONCURRENCY": "0"}) == 1


def test_a_web_concurrency_that_isnt_a_number_falls_back_to_one_with_a_warning() -> None:
    """T3-8: WEB_CONCURRENCY=abc raised ValueError in gunicorn.conf, so the
    container never started."""
    import os

    for raw in ("abc", "2.5", " "):
        full = {k: v for k, v in os.environ.items() if k != "WEB_CONCURRENCY"} | {"WEB_CONCURRENCY": raw}
        result = subprocess.run(
            [sys.executable, "-c", "import runpy, sys; print(runpy.run_path(sys.argv[1])['workers'])", str(CONF)],
            capture_output=True,
            text=True,
            timeout=60,
            env=full,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().splitlines()[-1] == "1"
        if raw.strip():
            assert "isn't a whole number; running 1 worker" in result.stderr


# --- WEB_CONCURRENCY through the container's real start command (G1-2) --------
#
# Gunicorn reads WEB_CONCURRENCY itself, with int(), before gunicorn.conf is
# loaded, so the conf's fallback above never ran for "abc", "2.5" or "": the
# container stopped. These run the Dockerfile's CMD after the entrypoint's
# scripts/gunicorn-env.sh, as the image does, and read the worker count back
# from gunicorn's own resolved settings.

ROOT = template_hygiene.REPO_ROOT


def _dockerfile_cmd() -> list[str]:
    line = next(ln for ln in (ROOT / "Dockerfile").read_text().splitlines() if ln.startswith("CMD ["))
    return [arg.replace("/app/", f"{ROOT}/") for arg in json.loads(line[len("CMD ") :])]


def _booted_workers(raw: str | None) -> tuple[int, str]:
    import os
    import shlex

    env = {k: v for k, v in os.environ.items() if k != "WEB_CONCURRENCY"}
    if raw is not None:
        env["WEB_CONCURRENCY"] = raw
    command = " ".join(shlex.quote(arg) for arg in [*_dockerfile_cmd(), "--print-config"])
    script = f". {shlex.quote(str(ROOT / 'scripts' / 'gunicorn-env.sh'))} && exec {command}"
    bindir = os.path.dirname(sys.executable)  # the venv's gunicorn
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120, env=env, cwd=ROOT)
    assert result.returncode == 0, result.stderr[-2000:]
    workers = next(ln for ln in result.stdout.splitlines() if ln.split("=")[0].strip() == "workers")
    return int(workers.split("=")[1]), result.stderr


def test_the_entrypoint_checks_web_concurrency_before_it_starts_the_command() -> None:
    entrypoint = (ROOT / "docker-entrypoint.sh").read_text()
    source = entrypoint.index(". /app/scripts/gunicorn-env.sh")
    assert source < entrypoint.rindex('exec "$@"')
    assert _dockerfile_cmd()[0] == "gunicorn"


def test_a_bad_or_empty_web_concurrency_boots_one_worker() -> None:
    for raw in ("abc", "2.5", "-3", "two"):
        workers, stderr = _booted_workers(raw)
        assert workers == 1, raw
        assert "isn't a whole number; running 1 worker" in stderr, raw
    for raw in ("", "  ", None):
        assert _booted_workers(raw)[0] == 1, repr(raw)


def test_web_concurrency_is_taken_and_capped() -> None:
    import runpy

    assert _booted_workers(" 2 ")[0] == 2
    most = 4 * runpy.run_path(str(CONF))["_cpus"]()
    workers, stderr = _booted_workers("100000")
    assert workers == most
    assert f"outside 1-{most}" in stderr


def test_the_cap_counts_the_cpus_the_container_may_use(tmp_path) -> None:
    """G3-9: under docker --cpus=1 on a 10-core host the cap was 40, from
    os.cpu_count(). The CPU quota (cgroup v2 cpu.max, v1 cfs quota) cuts it."""
    import os
    import runpy

    cpus = runpy.run_path(str(CONF))["_cpus"]
    try:
        allowed = len(os.sched_getaffinity(0))
    except AttributeError:
        allowed = os.cpu_count() or 1

    def cgroup(files: dict[str, str]) -> str:
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        return str(root)

    assert cpus(cgroup({"cpu.max": "100000 100000\n"})) == 1  # --cpus=1, cgroup v2
    assert cpus(cgroup({"cpu.max": "150000 100000\n"})) == min(2, allowed)  # --cpus=1.5 rounds up
    assert cpus(cgroup({"cpu.max": "max 100000\n"})) == allowed  # no quota
    assert cpus(cgroup({"cpu/cpu.cfs_quota_us": "100000", "cpu/cpu.cfs_period_us": "100000"})) == 1  # v1
    assert cpus(cgroup({"cpu/cpu.cfs_quota_us": "-1", "cpu/cpu.cfs_period_us": "100000"})) == allowed
    assert cpus(str(tmp_path / "none")) == allowed  # no cgroup files: the CPUs it may run on
