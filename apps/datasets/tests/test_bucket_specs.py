"""A malformed hand-authored bucket list is refused, the same way on every road.

A bucket without ``key`` or ``label``, a bucket that isn't an object, or one with
no shape (``lo``, ``value``, ``values`` or ``other``) was a 500 on REST
(KeyError / AttributeError) and -32603 on MCP. ``buckets.validate_buckets`` checks
the list where every road resolves it (main-review C1-16, G1-4)."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.datasets.tests.test_cells_sort_median_lookups import KEY, seeded  # noqa: F401 (fixture)
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()

BAD = [
    ([{"key": "a", "values": ["GET"]}], "buckets[0]: needs a label"),
    ([{"label": "a", "values": ["GET"]}], "buckets[0]: needs a key"),
    (["x"], "buckets[0]: must be an object"),
    ([{"key": "a", "label": "A"}], "buckets[0]: needs one of lo/hi, value, values or other"),
    ([{"key": "a", "label": "A", "values": "GET"}], "buckets[0].values: must be a list"),
    ([{"key": "a", "label": "A", "value": "GET"}, {"key": "a", "label": "B", "value": "POST"}], "duplicate key 'a'"),
    ([], "buckets: at least one bucket"),
    ("[]", "buckets: must be a list"),
]


@pytest.mark.parametrize("buckets, why", BAD)
def test_python_refuses_it(seeded, buckets, why):  # noqa: F811
    with pytest.raises(ValueError, match=__import__("re").escape(why)):
        seeded.series({"field": "method", "buckets": buckets})
    if isinstance(buckets, list) and buckets:
        with pytest.raises(ValueError, match=__import__("re").escape(why)):
            seeded.rows(dimension={"field": "method", "buckets": buckets}, bucket="a")


@pytest.mark.parametrize("buckets, why", [b for b in BAD if isinstance(b[0], list) and b[0]])
def test_rest_answers_400(client, seeded, buckets, why):  # noqa: F811
    client.force_login(User.objects.create_user("bk-staff", password="x", is_staff=True))
    resp = client.get(reverse("datasets:series", args=[KEY]), {"dimension": "method", "buckets": json.dumps(buckets)})
    assert resp.status_code == 400 and why in resp.json()["error"]


@pytest.mark.parametrize("buckets, why", BAD)
def test_mcp_refuses_with_invalid_argument(client, seeded, buckets, why):  # noqa: F811
    staff = User.objects.create_user("bk-mcp", password="x", is_staff=True)
    _obj, raw = APIToken.create_token(user=staff, name="bk", access_level="staff")
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": f"query_dataset_{KEY}", "arguments": {"group_by": "method", "buckets": buckets}},
    }
    out = client.post(
        "/mcp", json.dumps(body), content_type="application/json", headers={"authorization": f"Bearer {raw}"}
    ).json()
    assert "result" in out, out  # never a raw -32603
    if buckets == []:
        return  # an empty list is no buckets at all over MCP: plain grouping
    error = json.loads(out["result"]["content"][0]["text"])["error"]
    assert out["result"]["isError"] and error["code"] == "invalid_argument"
    if isinstance(buckets, list):  # a string may be refused by the schema's type first
        assert why in error["message"]


def test_a_good_list_still_counts(seeded):  # noqa: F811
    series = seeded.series(
        {
            "field": "method",
            "buckets": [
                {"key": "get", "label": "Reads", "value": "GET"},
                {"key": "rest", "label": "Other", "other": True},
            ],
        }
    )
    assert [(s["key"], s["value"]) for s in series] == [("get", 3), ("rest", 3)]
