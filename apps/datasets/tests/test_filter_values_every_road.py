"""A filter value means one thing on every road (Test Lab evaluation 49).

A dataset is read in-process, over REST, over MCP and on the browse page, and a
flat filter key travels all four. Round 1 found a bare key coerced three ways:
a time or a decimal that wouldn't parse was a 500, a date outside five presets
or a boolean ``maybe`` silently returned every row, and a value the filter tree
accepted when it was saved could 500 when a page ran it. Every test here drives
the real path (the HTTP view, the JSON-RPC endpoint, the browse page) over a
throwaway model with one column of every type.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, models
from django.db.models import F
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.datasets.core import EMPTY_CHOICE, get_dataset
from apps.datasets.registry import dataset, unregister
from apps.smallstack.crud import EMPTY_FILTER_VALUE
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
KEY = "e49_probe"


class E49Region(models.Model):
    name = models.CharField(max_length=40)

    class Meta:
        app_label = "datasets_e49"
        managed = False

    def __str__(self) -> str:
        return self.name


class E49Probe(models.Model):
    STATUS = [("open", "Open"), ("closed", "Closed")]

    status = models.CharField(max_length=10, choices=STATUS, default="open")
    label = models.CharField(max_length=40, null=True, blank=True)
    qty = models.IntegerField(null=True)
    ratio = models.FloatField(null=True)
    amount = models.DecimalField(max_digits=8, decimal_places=2, null=True)
    flag = models.BooleanField(default=False)
    day = models.DateField(null=True)
    at = models.DateTimeField(null=True)
    tod = models.TimeField(null=True)
    dur = models.DurationField(null=True)
    uid = models.UUIDField(null=True)
    region = models.ForeignKey(E49Region, null=True, on_delete=models.CASCADE, db_constraint=False)

    class Meta:
        app_label = "datasets_e49"
        managed = False


@dataset(KEY, enable_api=True, enable_mcp=True)
def _probe(request=None):
    return E49Probe.objects.all()


@dataset(
    "e49_values",
    columns=[("region_name", "string")],
    enable_api=True,
)
def _probe_values(request=None):
    return E49Probe.objects.values("id", "status", "day", "qty").annotate(region_name=F("region__name"))


@dataset("e49_mistyped", columns=["status", ("label_text", "str")], filterable=["status", "label_text"])
def _probe_mistyped(request=None):
    return E49Probe.objects.annotate(label_text=F("label"))


@pytest.fixture(scope="module", autouse=True)
def _tables(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            editor.create_model(E49Region)
            editor.create_model(E49Probe)
    yield
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            editor.delete_model(E49Probe)
            editor.delete_model(E49Region)
    for key in (KEY, "e49_values", "e49_mistyped"):
        unregister(key)


@pytest.fixture(autouse=True)
def _tools():
    from apps.datasets.mcp_tools import register_dataset_tools

    register_dataset_tools()


TODAY = None  # set by the rows fixture (the local date when the test runs)
UID = uuid.UUID("12345678-1234-5678-1234-567812345678")


@pytest.fixture
def rows():
    """31 rows, so number and time columns are past the 30-value dropdown
    probe and get their own boxes. Row 0 is special: a known uuid, a duration
    of 1h30, today's date and a 23:30 time; rows 1..3 have a blank, NULL and
    blank label (the "(empty)" choice)."""
    global TODAY
    TODAY = timezone.localdate()
    north = E49Region.objects.create(name="North")
    south = E49Region.objects.create(name="South")
    for i in range(31):
        E49Probe.objects.create(
            status="open" if i % 3 else "closed",
            label=["Alpha", "", None, ""][i] if i < 4 else f"Label {i % 5}",
            qty=i,
            ratio=i / 2,
            amount=Decimal(i) + Decimal("0.25"),
            flag=bool(i % 2),
            day=TODAY - timedelta(days=i),
            at=timezone.make_aware(datetime.combine(TODAY - timedelta(days=i), time(12, 0))),
            tod=time(23, 30) if i == 0 else time(i % 24, 0 if i < 24 else 30),
            dur=timedelta(hours=1, minutes=30) if i == 0 else timedelta(minutes=i),
            uid=UID if i == 0 else uuid.uuid4(),
            region=north if i < 10 else south,
        )
    return {"north": north, "south": south}


@pytest.fixture
def staff():
    return User.objects.create_user("e49-staff", password="x", is_staff=True)


@pytest.fixture
def token(staff):
    _obj, raw = APIToken.create_token(user=staff, name="e49", access_level="staff")
    return raw


@pytest.fixture
def rest(token):
    return Client(headers={"authorization": f"Bearer {token}"})


@pytest.fixture
def browser(staff):
    client = Client()
    client.force_login(staff)
    return client


@pytest.fixture
def mcp(token):
    client = Client(headers={"authorization": f"Bearer {token}"})

    def _call(tool, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        resp = client.post("/mcp", json.dumps(body), content_type="application/json")
        data = resp.json()
        assert "result" in data, data  # never a raw -32603
        return data["result"]["isError"], json.loads(data["result"]["content"][0]["text"])

    return _call


def _scalar(rest, key=KEY, **params):
    return rest.get(reverse("datasets:scalar", args=[key]), params)


def _browse(browser, query: str = "", key=KEY):
    return browser.get(reverse("datasets:browse", args=[key]) + ("?" + query if query else ""))


def _count(**filters):
    return get_dataset(KEY).count(filters=filters)


# -- T1-1, G1-2: a value that won't parse is refused on every road ------------

BAD = [
    ("tod", "evening", "time of day"),
    ("tod", "25:00", "time of day"),
    ("tod", "18", "time of day"),  # T1-10: one grammar, H:MM at least
    ("amount", "abc", "number"),
    ("uid", "notauuid", "UUID"),
    ("qty", "1.5", "whole number"),
    ("qty", "abc", "number"),
    ("ratio", "abc", "number"),
    ("region", "x", "region"),
    ("flag", "maybe", "true/false"),
    ("day", "garbage", "ISO date"),
    ("at", "garbage", "ISO date"),
    ("dur", "soon", "dur"),
]


@pytest.mark.parametrize("name, value, says", BAD)
def test_a_bare_value_that_wont_parse_is_a_400_on_rest(rows, rest, name, value, says):
    resp = _scalar(rest, **{name: value})
    assert resp.status_code == 400, resp.content
    error = resp.json()["error"]["message"]
    assert error.startswith(f"{name}:") and says in error


@pytest.mark.parametrize("name, value, says", BAD)
def test_a_bare_value_that_wont_parse_is_an_mcp_error(rows, mcp, name, value, says):
    is_error, out = mcp(f"query_dataset_{KEY}", scalar=True, **{name: value})
    assert is_error is True and out["error"]["code"] == "invalid_argument"
    assert name in out["error"]["message"] and says in out["error"]["message"]


@pytest.mark.parametrize("name, value, says", BAD)
def test_a_bare_value_that_wont_parse_is_shown_on_the_browse_page(rows, browser, name, value, says):
    resp = _browse(browser, f"{name}={value}")
    assert resp.status_code == 200
    page = resp.content.decode()
    assert "These filters can&#x27;t be applied" in page and says in page
    assert resp.context["page_obj"].paginator.count == 0  # no rows, not every row


# -- T1-2: a bare date takes what a date takes, on every road -----------------


def test_a_bare_date_takes_iso_relative_periods_and_any_case(rows, rest, mcp, browser):
    iso = (TODAY - timedelta(days=3)).isoformat()
    cases = {
        iso: 1,
        "today-3d": 1,
        "Today": 1,
        "TODAY": 1,
        "today": 1,
        "week": 7,
        "last_30": 30,
        "LAST_30": 30,
    }
    for value, expected in cases.items():
        for name in ("day", "at"):
            assert _scalar(rest, **{name: value}).json()["value"] == expected, (name, value)
            assert mcp(f"query_dataset_{KEY}", scalar=True, **{name: value})[1]["value"] == expected
            assert _browse(browser, f"{name}={value}").context["page_obj"].paginator.count == expected


def test_a_relative_day_with_its_plus_unencoded_is_read_as_plus(rows, rest):
    # T3-11: '+' in a query string arrives as a space.
    resp = rest.get(reverse("datasets:scalar", args=[KEY]) + "?day__lte=today+2w")
    assert resp.status_code == 200 and resp.json()["value"] == 31
    assert _count(day="today 0d") == 1


def test_an_out_of_range_relative_day_says_so_on_the_flat_path(rows, rest):
    # G3-5: the same words as the tree.
    resp = _scalar(rest, day__gte="today-99999y")
    assert resp.status_code == 400 and "outside the calendar" in resp.json()["error"]["message"]
    resp = _scalar(rest, day="today-99999y")
    assert resp.status_code == 400 and "outside the calendar" in resp.json()["error"]["message"]


# -- typed values that do parse narrow, the same on every road ----------------


def test_typed_bare_values_narrow(rows, rest, mcp):
    cases = [
        ({"tod": "23:30"}, 1),
        ({"tod": "9:00"}, 1),  # T1-10: H:MM is accepted everywhere
        ({"amount": "3.25"}, 1),
        ({"uid": str(UID)}, 1),
        ({"dur": "01:30:00"}, 1),
        ({"region": str(rows["north"].pk)}, 10),
        ({"flag": "true"}, 15),
        ({"qty": "2.0"}, 1),
    ]
    for filters, expected in cases:
        assert _scalar(rest, **filters).json()["value"] == expected, filters
        assert mcp(f"query_dataset_{KEY}", scalar=True, **filters)[1]["value"] == expected, filters


def test_one_time_grammar_on_every_road(rows, rest):
    # T1-10: the bare key, the lookup and the tree agree on 9:00 and on 18.
    assert _scalar(rest, tod="9:00").json()["value"] == 1
    assert _scalar(rest, tod__gte="9:00").status_code == 200
    tree = json.dumps({"field": "tod", "op": ">=", "value": "9:00"})
    assert _scalar(rest, filter_tree=tree).status_code == 200
    for params in (
        {"tod": "18"},
        {"tod__gte": "18"},
        {"filter_tree": json.dumps({"field": "tod", "op": "=", "value": "18"})},
    ):
        assert _scalar(rest, **params).status_code == 400, params


# -- G2-2: the tree validator proves the value runs ---------------------------


@pytest.mark.parametrize(
    "leaf",
    [
        {"field": "dur", "op": "=", "value": "soon"},
        {"field": "uid", "op": "=", "value": "nope"},
        {"field": "region", "op": "=", "value": "Region 1"},
        {"field": "region", "op": "in", "value": ["1", "two"]},
        {"field": "amount", "op": ">", "value": "lots"},
        {"field": "tod", "op": "=", "value": "25:00"},
        {"field": "qty", "op": "=", "value": "1.5"},
    ],
)
def test_the_tree_validator_refuses_a_value_the_column_cant_hold(rows, browser, rest, leaf):
    assert get_dataset(KEY).validate_filter_tree(leaf)
    # …so the browse page says it rather than a 500, and REST is a 400.
    resp = _browse(browser, "filter_tree=" + json.dumps(leaf))
    assert resp.status_code == 200 and resp.context["tree_error"]
    assert _scalar(rest, filter_tree=json.dumps(leaf)).status_code == 400


def test_a_metric_with_such_a_value_cant_be_saved(rows):
    from django.core.exceptions import ValidationError

    from apps.dashboards.models import Metric

    metric = Metric(key="e49_dur", name="Dur", dataset=KEY, filter_tree={"field": "dur", "op": "=", "value": "soon"})
    with pytest.raises(ValidationError):
        metric.full_clean()


def test_a_duration_and_uuid_that_do_parse_run_in_the_tree(rows):
    ds = get_dataset(KEY)
    assert ds.count(filter_tree={"field": "dur", "op": "=", "value": "01:30:00"}) == 1
    assert ds.count(filter_tree={"field": "uid", "op": "=", "value": str(UID)}) == 1


# -- G1-1: the calendar's last day ---------------------------------------------


def test_the_last_day_of_the_calendar_is_not_a_500(rows, rest, browser):
    assert _scalar(rest, at__lte="9999-12-31").json()["value"] == 31
    assert _scalar(rest, at__gt="9999-12-31").json()["value"] == 0
    assert _scalar(rest, at="9999-12-31").json()["value"] == 0
    between = {"field": "at", "op": "between", "value": "2000-01-01", "value2": "9999-12-31"}
    assert _scalar(rest, filter_tree=json.dumps(between)).json()["value"] == 31
    assert _browse(browser, "at__lte=9999-12-31").context["page_obj"].paginator.count == 31


# -- G3-4, T1-11/G2-5: between ------------------------------------------------


def test_a_time_between_with_low_after_high_wraps_midnight(rows):
    ds = get_dataset(KEY)
    # tod: 23:30 (row 0) and i:00 for i in 1..30 (i % 24): 01:00, 02:00 twice each.
    overnight = ds.count(filter_tree={"field": "tod", "op": "between", "value": "22:00", "value2": "02:00"})
    expected = E49Probe.objects.filter(models.Q(tod__gte=time(22)) | models.Q(tod__lte=time(2))).count()
    assert overnight == expected and expected > 0
    assert not ds.validate_filter_tree({"field": "tod", "op": "between", "value": "22:00", "value2": "02:00"})


@pytest.mark.parametrize(
    "leaf",
    [
        {"field": "qty", "op": "between", "value": 10, "value2": 2},
        {"field": "day", "op": "between", "value": "2026-11-30", "value2": "2026-11-01"},
        {"field": "at", "op": "between", "value": "today", "value2": "today-30d"},
        {"field": "day", "op": "between", "value": "today+2w", "value2": "today"},
    ],
)
def test_a_reversed_between_is_refused(rows, rest, leaf):
    problems = get_dataset(KEY).validate_filter_tree(leaf)
    assert problems and "swap" in problems[0]
    resp = _scalar(rest, filter_tree=json.dumps(leaf))
    assert resp.status_code == 400 and "swap" in resp.json()["error"]["message"]


def test_a_between_that_isnt_reversed_still_runs(rows):
    ds = get_dataset(KEY)
    assert ds.count(filter_tree={"field": "at", "op": "between", "value": "today-2d", "value2": "today"}) == 3
    # an instant and the same day: the window is the rest of that day, not reversed
    leaf = {"field": "at", "op": "between", "value": f"{TODAY.isoformat()}T10:00", "value2": TODAY.isoformat()}
    assert ds.count(filter_tree=leaf) == 1
    # a fixed date against a relative day is left to the calendar (empty, not refused)
    assert not ds.validate_filter_tree({"field": "day", "op": "between", "value": "9000-01-01", "value2": "today"})


# -- T3-4: an API caller is told about a key the dataset doesn't take ---------


@pytest.mark.parametrize(
    "params, names",
    [
        ({"bogus__gte": "5"}, "bogus__gte"),
        ({"label__isnull": "true"}, "label__isnull"),
        ({"status__in": "open,closed"}, "status__in"),
        ({"tod__between": "09:00"}, "tod__between"),
        ({"status": "opne"}, "opne"),
        ({"status__ne": "shut"}, "shut"),
    ],
)
def test_an_unknown_key_or_choice_is_a_400_for_an_api_caller(rows, rest, staff, params, names):
    resp = _scalar(rest, **params)
    assert resp.status_code == 400 and names in resp.json()["error"]["message"]
    # A session caller asking for JSON is told too.
    session = Client()
    session.force_login(staff)
    resp = session.get(reverse("datasets:scalar", args=[KEY]), params, HTTP_ACCEPT="application/json")
    assert resp.status_code == 400
    # A browser following a link isn't (the address may carry anything).
    assert session.get(reverse("datasets:scalar", args=[KEY]), params).status_code in (200, 400)


def test_reserved_params_lookups_and_widget_params_are_known(rows, rest):
    ok = [
        {"limit": "5", "ordering": "-qty", "offset": "0"},
        {"day__period": "mtd", "qty__gt": "3", "label__icontains": "lab", "status__ne": "open"},
        {"status": "open", "label": EMPTY_CHOICE},
    ]
    for params in ok:
        assert rest.get(reverse("datasets:rows", args=[KEY]), params).status_code == 200, params
    assert rest.get(reverse("datasets:rows", args=[KEY]), {"format": "csv"}).status_code == 200
    for w in rest.get(reverse("datasets:schema", args=[KEY])).json()["filters"]:
        assert not get_dataset(KEY).unknown_filter_problems({w["param"]: ""}), w


def test_mcp_refuses_a_value_a_choices_column_cant_hold(rows, mcp):
    is_error, out = mcp(f"query_dataset_{KEY}", scalar=True, status="opne")
    assert is_error is True and out["error"]["code"] == "invalid_argument" and "opne" in out["error"]["message"]


# -- T1-3, T1-9 ----------------------------------------------------------------


def test_a_values_dataset_keeps_its_values_keys_as_typed_columns(rows, rest):
    ds = get_dataset("e49_values")
    types = dict(ds.columns())
    assert types["status"] == "string" and types["day"] == "date" and types["qty"] == "integer"
    assert types["region_name"] == "string"
    open_rows = E49Probe.objects.filter(status="open").count()
    assert _scalar(rest, key="e49_values", status="open").json()["value"] == open_rows
    assert _scalar(rest, key="e49_values", day="week").json()["value"] == 7
    assert ds.count(filter_tree={"field": "qty", "op": ">=", "value": 30}) == 1


def test_a_mistyped_column_is_text_on_both_roads(rows):
    ds = get_dataset("e49_mistyped")
    tree = ds.count(filter_tree={"field": "label_text", "op": "contains", "value": "label 1"})
    flat = ds.count(filters={"label_text__icontains": "label 1"})
    assert tree == flat == E49Probe.objects.filter(label__icontains="label 1").count() > 0


# -- the "(empty)" choice: T1-5, T2-8 ------------------------------------------


def test_blank_and_null_are_one_empty_choice_not_a_second_all(rows, browser, rest):
    assert EMPTY_CHOICE == EMPTY_FILTER_VALUE
    label = next(f for f in get_dataset(KEY).schema()["filters"] if f["name"] == "label")
    values = [c[0] for c in label["choices"]]
    assert values.count("") == 1 and EMPTY_CHOICE in values
    page = _browse(browser).content.decode()
    select = page.split('id="f-label"', 1)[1].split("</select>", 1)[0]
    assert select.count("selected") == 1 and "(empty)" in select
    blank = E49Probe.objects.filter(models.Q(label="") | models.Q(label__isnull=True)).count()
    assert blank == 3
    assert _scalar(rest, label=EMPTY_CHOICE).json()["value"] == blank
    resp = _browse(browser, f"label={EMPTY_CHOICE}")
    assert resp.context["page_obj"].paginator.count == blank
    tree = json.loads(parse_qs(urlparse(resp.context["metric_url"]).query)["filter_tree"][0])
    assert tree == {"field": "label", "op": "isnull", "value": True}


# -- the browse bar's widgets: T1-4/T2-9, T1-6/T2-7, T2-12, G1-3 -------------


def _widget(name, request=None):
    return next(f for f in get_dataset(KEY).schema(request)["filters"] if f["name"] == name)


def test_fk_choices_come_from_the_rows(rows, browser):
    region = _widget("region")
    assert region["type"] == "choice"
    assert [c[1] for c in region["choices"]] == ["All", "North", "South"]
    page = _browse(browser).content.decode()
    assert "North</option>" in page


def test_an_fk_past_the_ceiling_is_an_id_box_not_an_empty_dropdown(rows, browser, monkeypatch):
    from apps.datasets.core import Dataset

    monkeypatch.setattr(Dataset, "_FK_CHOICE_MAX", 1)
    region = _widget("region")
    assert region["type"] == "number" and "choices" not in region
    page = _browse(browser).content.decode()
    assert 'id="f-region" type="number"' in page and 'placeholder="id…"' in page
    resp = _browse(browser, f"region={rows['north'].pk}")
    assert resp.context["page_obj"].paginator.count == 10 and resp.context["metric_url"]


def test_time_and_number_columns_get_typed_boxes(rows, browser):
    assert _widget("tod")["type"] == "time"
    assert _widget("qty")["type"] == "number"
    assert _widget("ratio")["type"] == "number"
    page = _browse(browser).content.decode()
    assert 'id="f-tod" type="time" name="tod"' in page
    assert 'id="f-qty" type="number" step="any" name="qty"' in page


def test_a_relative_bound_in_the_address_shows_in_its_box(rows, browser):
    resp = _browse(browser, "day__lt=today-29d")
    assert resp.context["page_obj"].paginator.count == 1
    page = resp.content.decode()
    assert 'id="f-day-lt" type="text" name="day__lt" value="today-29d"' in page
    assert 'id="f-day-gte" type="date"' in page


@pytest.mark.parametrize(
    "query, filters",
    [
        ("status__ne=open", {"status__ne": "open"}),
        ("at__lte=" + "today-5d", {"at__lte": "today-5d"}),
        ("at__gt=today-5d", {"at__gt": "today-5d"}),
        ("day__period=last_7", {"day__period": "last_7"}),
        ("label__icontains=LABEL 2", {"label__icontains": "LABEL 2"}),
        ("qty__lte=4", {"qty__lte": "4"}),
    ],
)
def test_the_browse_page_honours_every_lookup_rest_does(rows, browser, rest, query, filters):
    resp = _browse(browser, query)
    expected = _scalar(rest, **filters).json()["value"]
    assert expected < 31  # it narrows
    assert resp.context["page_obj"].paginator.count == expected
    page = resp.content.decode()
    assert "Also applied" in page
    for name, value in filters.items():
        assert f'type="hidden" name="{name}" value="{value}"' in page
    # …and Make a metric keeps it: the metric counts what the page showed.
    tree = json.loads(parse_qs(urlparse(resp.context["metric_url"]).query)["filter_tree"][0])
    assert get_dataset(KEY).count(filter_tree=tree) == expected


def test_a_lookup_the_column_doesnt_take_is_refused_on_the_browse_page(rows, browser):
    resp = _browse(browser, "label__isnull=1")
    assert resp.context["blocked"] and "label__isnull" in resp.context["filter_error"]
    assert resp.context["page_obj"].paginator.count == 0


# -- G2-1: every quick-filter widget becomes a valid metric -------------------


def _sample(widget):
    """A value the browse bar's control for *widget* would submit."""
    kind = widget["type"]
    if widget.get("range"):
        return "week"
    if kind in ("choice", "boolean"):
        return next(c[0] for c in widget["choices"] if c[0] not in ("", EMPTY_CHOICE))
    if kind == "text" and widget.get("placeholder") == "equals…":
        return {"dur": "00:05:00", "uid": str(UID)}[widget["name"]]
    return {"time": "05:00", "number": "4", "text": "abel"}[kind]


def test_every_quick_filter_widget_turns_into_a_valid_metric(rows, browser):
    widgets = get_dataset(KEY).schema()["filters"]
    kinds = {w["type"] for w in widgets} | {"range" for w in widgets if w.get("range")}
    assert {"choice", "boolean", "time", "number", "range"} <= kinds
    for w in widgets:
        value = _sample(w)
        resp = _browse(browser, f"{w['param']}={value}")
        assert resp.status_code == 200, w
        assert not resp.context["keep_problem"], (w["name"], resp.context["keep_problem"])
        assert resp.context["metric_url"], w["name"]
        tree = json.loads(parse_qs(urlparse(resp.context["metric_url"]).query)["filter_tree"][0])
        assert not get_dataset(KEY).validate_filter_tree(tree), (w["name"], tree)
        assert get_dataset(KEY).count(filter_tree=tree) == resp.context["page_obj"].paginator.count, w["name"]
        # the range bounds too
        if w.get("range"):
            resp = _browse(browser, f"{w['name']}__gte=today-3d&{w['name']}__lt=today")
            assert resp.context["metric_url"], w["name"]


def test_the_crud_list_pipeline_takes_the_empty_choice_too(rows):
    """The CRUD list bar shares _build_filter_meta, so it offers "(empty)" as
    well: its own filter pipeline must apply it, not compare with the word."""
    from apps.datasets.core import _fake_request
    from apps.smallstack.crud import _apply_list_filters, _build_filter_meta

    meta = _build_filter_meta(E49Probe, "label", queryset=E49Probe.objects.all())
    assert (EMPTY_FILTER_VALUE, "(empty)") in meta["choices"] and ("", "") not in meta["choices"]

    class _Config:
        model = E49Probe

        def _resolve_filter_fields(self):
            return ["label"]

    qs = _apply_list_filters(E49Probe.objects.all(), _fake_request(None, f"label={EMPTY_FILTER_VALUE}"), _Config())
    assert qs.count() == 3


# -- follow-up pass (gate V1, V2) ---------------------------------------------


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"at__lte": "9999-12-31T23:59"}, 31),
        ({"at": "9999-12-31T23:59"}, 0),
        ({"at__gt": "9999-12-31T23:59"}, 0),
        ({"at__lt": "9999-12-31T23:59"}, 31),
        ({"filter_tree": json.dumps({"field": "at", "op": "<=", "value": "9999-12-31T23:59"})}, 31),
        (
            {
                "filter_tree": json.dumps(
                    {"field": "at", "op": "between", "value": "2000-01-01", "value2": "9999-12-31T23:59"}
                )
            },
            31,
        ),
    ],
)
def test_a_datetime_past_the_calendar_end_west_of_utc_is_clamped(rows, rest, browser, params, expected):
    # V1-1: the site is America/New_York (UTC-5), so 9999-12-31T23:59 is past year 9999 in UTC.
    resp = _scalar(rest, **params)
    assert resp.status_code == 200, resp.content
    assert resp.json()["value"] == expected
    page = _browse(browser, "&".join(f"{k}={v}" for k, v in params.items()))
    assert page.status_code == 200 and page.context["page_obj"].paginator.count == expected


@pytest.mark.parametrize(
    "filters, expected",
    [
        ({"at": "0001-01-01"}, 0),
        ({"at__gte": "0001-01-01"}, 31),
        ({"at__lt": "0001-01-01T05:00"}, 0),
        ({"at__gt": "0001-01-01T05:00"}, 31),
    ],
)
def test_a_datetime_at_the_calendar_start_east_of_utc_is_clamped(rows, settings, filters, expected):
    # V1-1: in Tokyo (UTC+9) the first day's midnight is before year 1 in UTC.
    settings.TIME_ZONE = "Asia/Tokyo"
    ds = get_dataset(KEY)
    assert ds.count(filters=filters) == expected
    name, _, lookup = next(iter(filters)).partition("__")
    op = {"": "=", "gte": ">=", "lt": "<", "gt": ">"}[lookup]
    assert ds.count(filter_tree={"field": name, "op": op, "value": next(iter(filters.values()))}) == expected


def test_a_metric_past_the_calendar_end_saves_and_evaluates(rows, staff):
    from apps.dashboards.metrics import evaluate, request_for
    from apps.dashboards.models import Metric

    metric = Metric(
        key="e49_edge", name="Edge", dataset=KEY, filter_tree={"field": "at", "op": "<=", "value": "9999-12-31T23:59"}
    )
    metric.full_clean()
    metric.save()
    result = evaluate(metric, request_for(staff))
    assert getattr(result, "error", None) in (None, "") and getattr(result, "value", None) == 31


def test_ne_on_a_duration_or_uuid_is_coerced(rows, rest, mcp, browser):
    # V1-2: __ne was compared raw (a 500 for a valid duration, a 500 for a bad uuid).
    assert _scalar(rest, dur__ne="01:30:00").json()["value"] == 30
    assert _scalar(rest, uid__ne=str(UID)).json()["value"] == 30
    assert mcp(f"query_dataset_{KEY}", scalar=True, dur__ne="01:30:00")[1]["value"] == 30
    assert _browse(browser, "dur__ne=01:30:00").context["page_obj"].paginator.count == 30
    for name, value in (("uid__ne", "nope"), ("dur__ne", "soon"), ("qty__gte", "lots")):
        resp = _scalar(rest, **{name: value})
        assert resp.status_code == 400 and resp.json()["error"]["message"].startswith(name)
        is_error, out = mcp(f"query_dataset_{KEY}", scalar=True, **{name: value})
        assert is_error is True and name in out["error"]["message"]
        page = _browse(browser, f"{name}={value}")
        assert page.status_code == 200 and page.context["blocked"]


def test_a_duration_takes_no_icontains(rows, rest):
    assert "icontains" not in _widget("dur")["lookups"] and "ne" in _widget("dur")["lookups"]
    assert "icontains" in _widget("uid")["lookups"]
    assert _scalar(rest, dur__icontains="1:30").status_code == 400


def test_ne_empty_means_has_a_value(rows, rest):
    assert _scalar(rest, label__ne=EMPTY_CHOICE).json()["value"] == 28


@pytest.mark.parametrize(
    "leaf",
    [
        {"field": "label", "op": "=", "value": EMPTY_CHOICE},
        {"field": "label", "op": "!=", "value": EMPTY_CHOICE},
        {"field": "label", "op": "in", "value": [EMPTY_CHOICE, "Alpha"]},
        {"field": "qty", "op": "=", "value": EMPTY_CHOICE},
    ],
)
def test_the_empty_sentinel_is_refused_inside_a_tree(rows, rest, leaf):
    # V2-8: in a tree "no value" is isnull; the literal would count a clean 0.
    problems = get_dataset(KEY).validate_filter_tree(leaf)
    assert problems and "isnull" in problems[0]
    resp = _scalar(rest, filter_tree=json.dumps(leaf))
    assert resp.status_code == 400 and "isnull" in resp.json()["error"]["message"]


def test_the_mcp_bare_date_description_says_what_it_takes(token):
    # V1-7
    client = Client(headers={"authorization": f"Bearer {token}"})
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    tools = client.post("/mcp", json.dumps(body), content_type="application/json").json()["result"]["tools"]
    props = next(t for t in tools if t["name"] == f"query_dataset_{KEY}")["inputSchema"]["properties"]
    day = props["day"]["description"]
    assert "today-3d" in day and "mtd" in day and "2026-01-31" in day and "__empty__" in day
    assert "isnull" in props["label"]["description"]


def test_route_options_are_accepted_and_the_rest_named_accurately(rows, rest):
    # V1-8: grain is a series option (now honoured), _ a cache-buster.
    series = rest.get(reverse("datasets:series", args=[KEY]), {"dimension": "day", "grain": "month"})
    assert series.status_code == 200 and sum(p["value"] for p in series.json()["series"]) == 31
    assert (
        rest.get(reverse("datasets:series", args=[KEY]), {"dimension": "day", "grain": "fortnight"}).status_code == 400
    )
    assert rest.get(reverse("datasets:rows", args=[KEY]), {"_": "12345"}).status_code == 200
    resp = rest.get(reverse("datasets:rows", args=[KEY]), {"page": "2"})
    error = resp.json()["error"]["message"]
    assert (
        resp.status_code == 400 and "neither a filter" in error and "limit and offset" in error and "options:" in error
    )


@pytest.mark.parametrize(
    "query, names",
    [
        ("status=opne", "opne"),  # a value its choices can't hold
        ("label__isnull=true", "label__isnull"),  # a lookup the column doesn't take
        ("qty=lots", "qty"),  # a value that won't parse
    ],
)
def test_the_browse_page_refuses_what_would_show_a_wrong_number(rows, browser, query, names):
    # V1-9: no rows and a notice, never every row or a silent 0.
    resp = _browse(browser, query)
    assert resp.context["blocked"] and names in resp.context["filter_error"]
    assert "These filters can&#x27;t be applied" in resp.content.decode()
    assert resp.context["page_obj"].paginator.count == 0


@pytest.mark.parametrize(
    "query, names", [("utm_source=news", "utm_source"), ("bogus__gte=5&fbclid=x", "bogus__gte, fbclid")]
)
def test_the_browse_page_ignores_a_key_that_names_no_column_and_says_so(rows, browser, query, names):
    # V1-9 (lead): a link's utm_source must not blank the page.
    resp = _browse(browser, query + "&status=open")
    assert not resp.context["blocked"] and not resp.context["filter_error"]
    assert resp.context["page_obj"].paginator.count == E49Probe.objects.filter(status="open").count()
    assert f"Ignored: {names} — not a filter on this dataset." in resp.content.decode()
    assert resp.context["metric_url"]  # still keepable


def test_a_long_relative_day_is_outside_the_calendar_on_every_road(rows, rest):
    # G3-5 (rest): six digits.
    for params in (
        {"day__gte": "today-740000d"},
        {"day": "today-740000d"},
        {"at__gte": "today-740000d"},
        {"filter_tree": json.dumps({"field": "day", "op": ">=", "value": "today-740000d"})},
    ):
        resp = _scalar(rest, **params)
        message = resp.json()["error"]["message"]
        assert resp.status_code == 400 and "outside the calendar" in message, (params, resp.content)


# -- second follow-up (gate W1) -------------------------------------------------


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Tokyo", "UTC"])
@pytest.mark.parametrize(
    "value, value2",
    [("9999-12-31T23:59", "9999-12-31T20:00"), ("0001-01-01T05:00", "0001-01-01T03:00")],
)
def test_a_reversed_between_past_a_calendar_edge_is_refused_in_every_zone(rows, rest, settings, zone, value, value2):
    # W1-5: reversal is judged on the values as written, before the edge clamp.
    settings.TIME_ZONE = zone
    leaf = {"field": "at", "op": "between", "value": value, "value2": value2}
    resp = _scalar(rest, filter_tree=json.dumps(leaf))
    assert resp.status_code == 400 and "swap" in resp.json()["error"]["message"], (zone, resp.content)
    # …and the right way round it still runs (clamped, no overflow).
    ok = _scalar(rest, filter_tree=json.dumps({**leaf, "value": value2, "value2": value}))
    assert ok.status_code == 200 and ok.json()["value"] == 0


def test_an_error_names_the_key_sent_and_what_the_column_holds(rows, rest):
    # W1-8
    error = _scalar(rest, status__ne="opne").json()["error"]["message"]
    assert error.startswith("status__ne: 'opne'") and "status's values" in error
    error = _scalar(rest, dur__icontains="1:30").json()["error"]["message"]
    assert "'dur' (duration)" in error and "string" not in error
    error = _scalar(rest, uid__gte="x").json()["error"]["message"]
    assert "'uid' (uuid)" in error
