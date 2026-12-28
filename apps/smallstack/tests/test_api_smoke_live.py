"""``api_smoke`` (``make api-test``) against a real server, not a mocked urlopen.

``test_api_smoke.py`` mocks ``urllib`` and so answers whatever the command
sends: when REST lists began refusing ``?limit=``, the command's sample call
(``?limit=3``) failed on every fresh setup while those tests stayed green
(evaluation 56, H1-1). Here the command runs as ``make api-test`` runs it, over
HTTP to ``live_server``: the real URLconf, middleware and REST list code answer
the schema call and the sample call.
"""

from __future__ import annotations

import io
import json

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def admin():
    # make setup's create_dev_superuser: the first staff user is who api_smoke mints for.
    return get_user_model().objects.create_superuser("smoke-admin", "smoke@example.com", "pw")


def _run(live_server, *args) -> dict:
    out = io.StringIO()
    try:
        call_command("api_smoke", "--base-url", live_server.url, "--json", *args, stdout=out)
    except SystemExit as exc:  # a FAIL exits non-zero after printing the JSON summary
        raise AssertionError(f"api_smoke exited {exc.code}: {out.getvalue()}") from exc
    return json.loads(out.getvalue())


def test_make_api_test_passes_against_a_real_server(live_server, admin):
    result = _run(live_server)
    names = [s["name"] for s in result["steps"]]
    assert result["status"] == "PASS", result
    # The sample call really ran (not skipped): the schema named an endpoint and it answered.
    assert len(names) == 2 and names[1].startswith("GET /"), names
    sample = result["steps"][1]
    assert sample["status"] == "PASS" and "results" in sample["response"], sample
    assert len(sample["response"]["results"]) <= 3
    # The token it minted is revoked (read back).
    assert not APIToken.objects.filter(user=admin, name__startswith="api-smoke-", is_active=True).exists()


@pytest.mark.parametrize(
    "endpoint",
    ["/smallstack/api/status/endpoints/?limit=3", "/smallstack/api/dashboards/metrics/?limit=1&ordering=name"],
)
def test_a_client_that_pages_with_limit_still_passes(live_server, admin, endpoint):
    """Anything that sent ``?limit=`` (as api_smoke did, and as MCP ``list_*`` spell it) keeps working."""
    result = _run(live_server, "--endpoint", endpoint)
    assert result["status"] == "PASS", result
