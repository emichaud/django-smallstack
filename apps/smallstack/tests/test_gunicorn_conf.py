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
