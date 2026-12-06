# ruff: noqa: E501 — the page scripts below are JavaScript; their long lines stay as they are.
"""The condition builder in a real browser (Test Lab evaluation 49).

The builder's fixes are behaviour: a control's width, a colour's contrast, where
keyboard focus lands, what a click stores. Reading the source can't prove any
of it, so these tests drive the real JS and CSS in headless Chromium against a
live server, over a throwaway model with every column kind the builder draws.

Opt-in, so ``make test`` stays fast and needs no browser:

    make ui-test                     # SMALLSTACK_UI_TESTS=1, Playwright via uv --with
    # first time only: uv run --with playwright playwright install chromium

Without ``SMALLSTACK_UI_TESTS=1``, or without Playwright, the module skips.
"""

from __future__ import annotations

import os

import pytest

if not os.environ.get("SMALLSTACK_UI_TESTS"):
    pytest.skip("browser tests are opt-in: `make ui-test`", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")
# Playwright's sync API keeps an event loop on this thread; the ORM calls the
# tests make between page actions are plain synchronous code.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

import json  # noqa: E402
from datetime import datetime, time, timedelta  # noqa: E402

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection, models  # noqa: E402
from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.dashboards.models import Dashboard, Metric  # noqa: E402
from apps.datasets.registry import dataset, unregister  # noqa: E402
from apps.smallstack.tests.browser_support import COUNT_REQUESTS, Quiet  # noqa: E402

pytestmark = [pytest.mark.ui, pytest.mark.django_db(transaction=True)]

User = get_user_model()
PALETTES = ["", "django", "dark-blue", "orange", "purple", "gold", "high-contrast"]


class UiRegion(models.Model):
    name = models.CharField(max_length=40)

    class Meta:
        app_label = "datasets_ui"
        managed = False

    def __str__(self) -> str:
        return self.name


class UiDepot(models.Model):
    #: Its label is its name (labels.label_fields_for): a name finds any depot.
    label_fields = ("name",)
    name = models.CharField(max_length=40)

    class Meta:
        app_label = "datasets_ui"
        managed = False

    def __str__(self) -> str:
        return self.name


class UiShipment(models.Model):
    PRIORITY = [("low", "Low"), ("med", "Medium"), ("high", "High")]
    STATUS = [("open", "Open"), ("progress", "In progress"), ("hold", "On hold"), ("closed", "Closed")]
    STAGE = [
        ("a", "Awaiting confirmation from the customer's procurement department before release"),
        ("b", "Ready"),
        ("c", "Held at customs pending documentation review and duty payment"),
    ]
    priority = models.CharField(max_length=8, choices=PRIORITY)
    status = models.CharField(max_length=8, choices=STATUS)
    stage = models.CharField(max_length=2, choices=STAGE)
    note = models.CharField(max_length=40, blank=True)
    fragile = models.BooleanField(default=False)
    maybe = models.BooleanField(null=True)
    weight = models.IntegerField()
    shipped_on = models.DateField()
    due_on = models.DateField(null=True)
    created_at = models.DateTimeField()
    pickup_time = models.TimeField()
    region = models.ForeignKey(UiRegion, on_delete=models.CASCADE, db_constraint=False)
    depot = models.ForeignKey(UiDepot, on_delete=models.CASCADE, db_constraint=False)

    class Meta:
        app_label = "datasets_ui"
        managed = False


@dataset("ui_shipments", label="UI shipments", enable_api=True)
def _shipments(request=None):
    return UiShipment.objects.all()


@dataset("ui_lite", label="UI shipments (lite)", enable_api=True, filterable=["shipped_on", "priority", "weight"])
def _lite(request=None):
    return UiShipment.objects.all()


@pytest.fixture(scope="module", autouse=True)
def _tables(django_db_setup, django_db_blocker):
    # Unmanaged and outside INSTALLED_APPS: a transactional test's flush leaves them.
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            for m in (UiRegion, UiDepot, UiShipment):
                editor.create_model(m)
        regions = [UiRegion.objects.create(name=f"Region {i}") for i in range(1, 41)]
        depots = [UiDepot.objects.create(name=f"Depot {i}") for i in range(1, 121)]
        today = timezone.localdate()
        for i in range(120):  # every depot used: past the 100-row list ceiling
            day = today - timedelta(days=i * 2)
            UiShipment.objects.create(
                priority=["low", "med", "high"][i % 3],
                status=["open", "progress", "hold", "closed"][i % 4],
                stage="abc"[i % 3],
                note=["", "call ahead", "leave at door"][i % 3],
                fragile=bool(i % 2),
                maybe=[None, True, False][i % 3],
                weight=i,
                shipped_on=day,
                due_on=None if i % 2 else day + timedelta(days=5),
                created_at=timezone.make_aware(datetime.combine(day, time(i % 24, 15))),
                pickup_time=time(6 + i % 12, 30),
                region=regions[i % 40],
                depot=depots[i],
            )
        # Past the 5,000 labels one search may read without label fields:
        # 5,000 more depots, each on a shipment, so "Depot 5100" is well past
        # the first 5,000 referenced rows (Z1-6).
        more = UiDepot.objects.bulk_create([UiDepot(name=f"Depot {i}") for i in range(121, 5121)])
        UiShipment.objects.bulk_create(
            [
                UiShipment(
                    priority="low",
                    status="open",
                    stage="b",
                    note="",
                    fragile=False,
                    weight=1,
                    shipped_on=today,
                    created_at=timezone.now(),
                    pickup_time=time(9, 0),
                    region=regions[0],
                    depot=d,
                )
                for d in more
            ]
        )
    yield
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            for m in (UiShipment, UiDepot, UiRegion):
                editor.delete_model(m)
    for key in ("ui_shipments", "ui_lite"):
        unregister(key)


# -- the browser ----------------------------------------------------------------


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def admin(db):
    return User.objects.create_superuser("ui_admin", "ui@example.com", "pw")


def _palette(user, palette: str, theme: str) -> None:
    p = user.profile
    p.color_palette, p.theme_preference = palette, theme
    p.save()


class UI:
    """A logged-in page plus the few moves the tests repeat."""

    MOUNTS = {"metric": "#mb-tree", "card": "#cb-tree", "browse": "#ds-tree"}

    def __init__(self, browser, live_server, user, width=1280, tz=None):
        c = Client()
        c.force_login(user)
        self.ctx = browser.new_context(
            viewport={"width": width, "height": 900}, base_url=live_server.url, timezone_id=tz
        )
        self.ctx.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": c.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": live_server.url,
                }
            ]
        )
        # The test touches the database only while the page is quiet (X2-7):
        # browser_support.Quiet, and the root conftest's one-view-at-a-time server.
        self.ctx.add_init_script(COUNT_REQUESTS)
        self.page = self.ctx.new_page()
        self.page.set_default_timeout(15000)  # a ceiling on waits for conditions; a loaded machine is slow
        self.quiet = Quiet(self.page)
        self.errors: list[str] = []
        self.posts: list[str] = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on(
            "console",
            lambda m: self.errors.append(m.text) if "Content Security" in m.text or "EvalError" in m.text else None,
        )
        self.page.on(
            "request",
            lambda r: (
                self.posts.append(r.url)
                if r.method == "POST" and "/dashboards/" in r.url and "preview" not in r.url
                else None
            ),
        )

    def go(self, url: str) -> None:
        self.page.goto(url)
        self.page.wait_for_load_state("networkidle")
        self.quiet.settle()

    def db(self) -> None:
        """Before the test thread reads or writes the database: the page is quiet."""
        if self.page.url != "about:blank":
            self.quiet.settle()

    def open(self, place: str, key: str = "ui_shipments") -> str:
        m = self.MOUNTS[place]
        if place == "browse":
            self.go(f"/smallstack/datasets/browse/{key}/")
            self.page.evaluate("() => { const d = document.querySelector('details.ds-more'); if (d) d.open = true; }")
        else:
            self.go(
                "/smallstack/dashboards/metrics/new/" if place == "metric" else "/smallstack/dashboards/components/new/"
            )
            self.page.select_option('select[name="dataset"]' if place == "metric" else "#cb-dataset", key)
            self.page.locator(f"{m} .ft-group").first.wait_for()
        return m

    def edit_metric(self, tree: dict) -> str:
        self.db()
        m = Metric.objects.create(
            key=f"ui_{Metric.objects.count()}", name="UI", dataset="ui_shipments", source="dataset"
        )
        Metric.objects.filter(pk=m.pk).update(filter_tree=tree)  # stored as an agent might, unvalidated
        self.go(f"/smallstack/dashboards/metrics/{m.pk}/edit/")
        self.page.locator("#mb-tree .ft-leaf").first.wait_for()
        return "#mb-tree"

    def add(self, m: str, group: int = 0):
        g = self.page.locator(f"{m} .ft-group").nth(group)
        g.locator(":scope > .ft-head button", has_text="+ condition").click()
        return g.locator(":scope > .ft-leaf").last

    def leaf(self, m: str, i: int):
        return self.page.locator(f"{m} .ft-leaf").nth(i)

    def set(self, m: str, i: int, field: str, op: str | None = None):
        self.leaf(m, i).locator('select[aria-label="Field"]').select_option(field)
        if op:
            self.leaf(m, i).locator('select[aria-label="Operator"]').select_option(op)
        return self.leaf(m, i)

    def tree(self) -> dict:
        return json.loads(self.page.locator('[name="filter_tree"]').first.input_value() or "{}")

    def active(self) -> dict:
        return self.page.evaluate("""() => { const a = document.activeElement, box = a && a.closest('[data-ft-path]');
            return {tag: a.tagName, role: a.getAttribute('data-ft-role'), path: box && box.getAttribute('data-ft-path')}; }""")

    def close(self) -> None:
        # Nothing may start or still run on the server when the database is
        # flushed after the test (a debounced live apply, a preview).
        self.quiet.stop()
        self.ctx.close()


@pytest.fixture
def ui(browser, live_server, admin):
    made: list[UI] = []

    def make(**kw):
        u = UI(browser, live_server, admin, **kw)
        made.append(u)
        return u

    yield make
    for u in made:
        u.close()


# -- T2-1, T1-14, G2-3, V2-1: nothing squeezed, at any width or depth ----------

SQUEEZE_JS = """(leaf) => {
  const grp = leaf.parentElement.getBoundingClientRect(), bad = [];
  leaf.querySelectorAll('.ft-cond select, .ft-cond input, .ft-cond button').forEach(e => {
    if (e.offsetParent === null) return;
    const r = e.getBoundingClientRect(), name = (e.getAttribute('aria-label') || e.type || e.tagName);
    if (e.tagName === 'SELECT' && !e.multiple || ['time','date','datetime-local'].includes(e.type)) {
      const c = e.cloneNode(true); if (e.tagName === 'SELECT') c.selectedIndex = e.selectedIndex;
      c.style.cssText = 'position:absolute;left:-9999px;width:auto;min-width:0;max-width:none;flex:none';
      e.parentNode.appendChild(c); const need = c.getBoundingClientRect().width; c.remove();
      if (r.width < need - 2) bad.push(`${name} ${Math.round(r.width)} < ${Math.round(need)}`);
    }
    if (e.tagName === 'BUTTON' && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).textOverflow !== 'ellipsis')
      bad.push(`${name} text spills`);
    if (r.right > grp.right + 1) bad.push(`${name} past its group`);
  });
  const seg = leaf.querySelector('.ft-segmented');
  return {bad, segRows: seg ? new Set([...seg.querySelectorAll('button')].map(b => Math.round(b.getBoundingClientRect().top))).size : 0};
}"""
CASES = [
    ("shipped_on", "between", "date"),
    ("shipped_on", "between", "+w"),
    ("pickup_time", "between", None),
    ("created_at", "between", "date"),
    ("shipped_on", "<", "+w"),
    ("status", "=", None),
    ("stage", "in", None),
]


@pytest.mark.parametrize("width", [1280, 1024, 390])
@pytest.mark.parametrize("place", ["metric", "card", "browse"])
@pytest.mark.parametrize("depth", [1, 3])
def test_no_control_is_squeezed(ui, place, width, depth):
    u = ui(width=width)
    m = u.open(place)
    gi = 0
    for _ in range(depth - 1):
        u.page.locator(f"{m} .ft-group").nth(gi).locator(":scope > .ft-head button", has_text="+ group").click()
        gi = u.page.locator(f"{m} .ft-group").count() - 1
        u.page.locator(f"{m} .ft-group").nth(gi).locator(":scope > .ft-leaf .ft-rm").first.click()
    problems = []
    for i, (field, op, when) in enumerate(CASES):
        leaf = u.add(m, gi)
        leaf.locator('select[aria-label="Field"]').select_option(field)
        leaf = u.page.locator(f"{m} .ft-group").nth(gi).locator(":scope > .ft-leaf").nth(i)
        leaf.locator('select[aria-label="Operator"]').select_option(op)
        leaf = u.page.locator(f"{m} .ft-group").nth(gi).locator(":scope > .ft-leaf").nth(i)
        for s in leaf.locator(".ft-when > select").all() if when else []:
            s.select_option(when)
    for i, case in enumerate(CASES):
        r = u.page.locator(f"{m} .ft-group").nth(gi).locator(":scope > .ft-leaf").nth(i).evaluate(SQUEEZE_JS)
        problems += [f"{case}: {b}" for b in r["bad"]]
        if case[0] == "status" and width >= 1024 and depth == 1 and r["segRows"] > 1:
            problems.append("the four-value segmented bar wraps")
    scroll = u.page.evaluate("() => document.documentElement.scrollWidth")
    assert scroll <= width + 1, f"the page scrolls sideways: {scroll}"
    assert not problems, problems


def test_edit_card_dialog_on_a_phone_keeps_a_deep_datetime_whole(ui, admin):
    """V2-1: at 390px, three levels down in the Edit card dialog, a datetime
    between's boxes were 176/150px of the 212 they need."""
    tree = {
        "and": [
            {"field": "shipped_on", "op": "between", "value": "today-30d", "value2": "today+2w"},
            {
                "or": [
                    {"field": "status", "op": "in", "value": ["open", "hold"]},
                    {
                        "and": [
                            {
                                "field": "created_at",
                                "op": "between",
                                "value": "2026-11-01T08:00",
                                "value2": "2026-11-30T17:00",
                            },
                            {"field": "priority", "op": "=", "value": "high"},
                        ]
                    },
                ]
            },
        ]
    }
    Dashboard.objects.create(
        name="UI board",
        slug="ui-board",
        owner=admin,
        layout=[
            {
                "id": "c1",
                "type": "metric",
                "dataset": "ui_shipments",
                "filter_tree": tree,
                "agg": "count",
                "x": 0,
                "y": 0,
                "w": 3,
                "h": 2,
            }
        ],
    )
    u = ui(width=390)
    u.go("/smallstack/dashboards/d/ui-board/")
    u.page.locator('.dash-cell-more[data-cell-menu="c1"]').click()
    u.page.locator('[data-card-action="edit"]').first.click()
    leaves = u.page.locator("#dash-card-dialog .ft-leaf")
    leaves.nth(3).wait_for()
    problems = []
    for i in range(leaves.count()):
        problems += leaves.nth(i).evaluate(SQUEEZE_JS)["bad"]
    assert not problems, problems


# -- T2-2, T2-10, V2-4, V2-5: toggles in every palette ---------------------------

COLOR_JS = r"""() => {
 const parse = c => { let m = c.match(/rgba?\(([^)]+)\)/); if (m) { const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number); return [p[0],p[1],p[2],p.length>3?p[3]:1]; }
   m = c.match(/color\(srgb ([^)]+)\)/); if (m) { const p = m[1].split(/[ \/]+/).filter(Boolean).map(Number); return [p[0]*255,p[1]*255,p[2]*255,p.length>3?p[3]:1]; } return null; };
 const lum = c => { const a = c.slice(0,3).map(v => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); }); return 0.2126*a[0]+0.7152*a[1]+0.0722*a[2]; };
 const cr = (a, b) => { const l1 = lum(a), l2 = lum(b); return Math.round((Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05)*100)/100; };
 const blend = (t, b) => [t[0]*t[3]+b[0]*(1-t[3]), t[1]*t[3]+b[1]*(1-t[3]), t[2]*t[3]+b[2]*(1-t[3]), 1];
 const bg = e => { const st = []; for (let n = e; n; n = n.parentElement) { const c = parse(getComputedStyle(n).backgroundColor); if (c && c[3] > 0) { st.push(c); if (c[3] >= 1) break; } }
   let r = [255,255,255,1]; if (st.length && st[st.length-1][3] >= 1) r = st.pop(); while (st.length) r = blend(st.pop(), r); return r; };
 window.__c = {parse, cr, bg}; }"""
MEASURE_JS = """(e) => { const g = window.__c, s = getComputedStyle(e), own = g.bg(e);
  const sur = g.bg(e.closest('.ft-values, .ft-head').parentElement);
  const bar = e.closest('.ft-segmented, .ft-joiner'), shadow = s.boxShadow.match(/rgba?\\([^)]*\\)|color\\([^)]*\\)/);
  return {text: g.cr(g.parse(s.color), own), fv: e.matches(':focus-visible'),
    edge: bar ? g.cr(g.parse(getComputedStyle(bar).borderTopColor), sur) : g.cr(g.parse(s.borderTopColor), sur),
    ring: s.outlineStyle === 'none' ? 0 : g.cr(g.parse(s.outlineColor), parseFloat(s.outlineOffset) >= 0 ? sur : own),
    cue: shadow ? g.cr(g.parse(shadow[0]), own) : null,
    deco: s.textDecorationLine.includes('underline') ? g.cr(g.parse(s.textDecorationColor), own) : null}; }"""


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("palette", PALETTES)
def test_toggles_read_and_show_focus_in_every_palette(ui, admin, palette, theme):
    _palette(admin, palette, theme)
    u = ui()
    m = u.open("metric")
    u.add(m)
    u.set(m, 0, "priority", "=")
    u.add(m)
    u.set(m, 1, "status", "in")
    u.page.evaluate(COLOR_JS)
    seg, chip = u.leaf(m, 0).locator(".ft-segmented button"), u.leaf(m, 1).locator(".ft-chips button")
    seg.nth(1).click()
    chip.nth(0).click()
    u.page.mouse.move(1, 1)
    got = {}
    for name, before in (("segment pressed", seg.nth(0)), ("segment", seg.nth(1)), ("chip", chip.nth(0))):
        before.focus()
        u.page.keyboard.press("Tab")  # keyboard focus, so :focus-visible applies
        got[name] = u.page.evaluate(f"() => ({MEASURE_JS})(document.activeElement)")
    chip.nth(1).focus()
    u.page.keyboard.press("Shift+Tab")
    got["chip pressed"] = u.page.evaluate(f"() => ({MEASURE_JS})(document.activeElement)")
    u.page.locator(f"{m} .ft-joiner button").nth(1).focus()
    u.page.keyboard.press("Shift+Tab")
    got["joiner pressed"] = u.page.evaluate(f"() => ({MEASURE_JS})(document.activeElement)")
    bad = []
    for k, r in got.items():
        if not r["fv"]:
            bad.append(f"{k}: no keyboard focus")
        if r["text"] < 4.5:
            bad.append(f"{k}: text {r['text']}")
        if r["ring"] < 3:
            bad.append(f"{k}: focus ring {r['ring']}")
        if "pressed" not in k and r["edge"] < 3:
            bad.append(f"{k}: resting edge {r['edge']}")
        if "pressed" in k and k != "chip pressed" and (r["cue"] or 0) < 3:
            bad.append(f"{k}: pressed bar {r['cue']}")  # V2-5
    # V2-4: a stored stranger's label, on a chip and on a segment.
    for tree, sel in (
        ({"field": "priority", "op": "in", "value": ["high", "urgent"]}, ".ft-chips button.ft-stray"),
        ({"field": "priority", "op": "=", "value": "urgent"}, ".ft-segmented button.ft-stray"),
    ):
        mm = u.edit_metric(tree)
        u.page.evaluate(COLOR_JS)
        r = u.page.locator(f"{mm} {sel}").evaluate(MEASURE_JS)
        if r["text"] < 4.5:
            bad.append(f"stray {sel}: text {r['text']}")
        if r["deco"] is not None and r["deco"] < 3:
            bad.append(f"stray {sel}: underline {r['deco']}")  # X2-6
    assert not bad, bad


def test_the_check_mark_is_not_in_the_name(ui):
    """V2-6: the chip's CSS "✓ " was read out as part of its name."""
    u = ui()
    m = u.open("metric")
    u.add(m)
    u.set(m, 0, "status", "in")
    u.leaf(m, 0).locator(".ft-chips button").first.click()
    assert u.page.get_by_role("button", name="Open", exact=True, pressed=True).count() == 1


# -- T2-3: focus and names ------------------------------------------------------


def test_focus_survives_every_redraw(ui):
    u = ui()
    m = u.open("metric")
    u.add(m)
    assert u.active() == {"tag": "SELECT", "role": "field", "path": "r.0"}
    f = u.leaf(m, 0).locator('select[aria-label="Field"]')
    f.focus()
    f.select_option("priority")
    assert u.active()["role"] == "field"
    o = u.leaf(m, 0).locator('select[aria-label="Operator"]')
    o.focus()
    o.select_option("in")
    assert u.active() == {"tag": "SELECT", "role": "op", "path": "r.0"}
    assert u.leaf(m, 0).get_attribute("aria-label") == "Condition on Priority"
    assert u.leaf(m, 0).locator(".ft-chips").get_attribute("aria-label") == "Priority"
    assert u.page.locator("#mb-tree").get_attribute("aria-live") is None
    u.page.locator(f"{m} .ft-head button", has_text="+ group").first.click()
    assert u.active()["path"] == "r.1.0"
    u.page.locator(f"{m} .ft-joiner button", has_text="ANY").first.focus()
    u.page.keyboard.press("Enter")
    assert u.active() == {"tag": "BUTTON", "role": "join-or", "path": "r"}
    u.leaf(m, 0).locator(".ft-rm").focus()
    u.page.keyboard.press("Enter")
    assert u.active()["tag"] != "BODY" and u.active()["path"]


# -- T2-5, V2-2, V2-3: an unfinished condition never saves ----------------------


@pytest.mark.parametrize(
    "field,op,fill",
    [
        ("status", "in", "chip on and off"),  # T2-5
        ("shipped_on", "=", None),  # V2-2: no day
        ("weight", ">", None),  # V2-2: no number
        ("weight", "between", "low only"),  # V2-2: one end
        ("priority", "=", None),  # V2-2: nothing pressed
    ],
)
def test_save_holds_an_unfinished_condition(ui, field, op, fill):
    u = ui()
    m = u.open("metric")
    u.page.fill('input[name="name"]', "unfinished")
    u.add(m)
    leaf = u.set(m, 0, field, op)
    if fill == "chip on and off":
        leaf.locator(".ft-chips button").first.click()
        leaf.locator(".ft-chips button").first.click()
    elif fill == "low only":
        leaf.locator(".ft-values input").first.fill("3")
    assert u.tree() == {}, "an unfinished condition is left out of the tree"
    hint = u.leaf(m, 0).locator(".ft-hint")
    assert "until then this condition is left out" in hint.inner_text()
    url = u.page.url
    u.page.locator("#mb-form button[type=submit]").first.click()
    u.page.wait_for_timeout(500)
    assert u.page.url == url and not u.posts, u.posts
    assert "ft-hint--warn" in hint.get_attribute("class")
    assert u.active()["path"] == "r.0"


def test_the_card_builder_holds_it_too(ui):
    u = ui()
    m = u.open("card")
    u.add(m)
    u.set(m, 0, "shipped_on", "<")
    u.leaf(m, 0).locator(".ft-when > select").select_option("date")
    u.page.locator("#cb-form button[type=submit]").last.click()
    u.page.wait_for_timeout(500)
    assert not u.posts and "ft-hint--warn" in u.leaf(m, 0).locator(".ft-hint").get_attribute("class")


def test_enter_on_a_builder_control_does_not_submit(ui):
    """V2-3: Enter on a select (implicit submission) posted a half-built condition."""
    u = ui()
    m = u.open("metric")
    u.page.fill('input[name="name"]', "enter")
    u.add(m)
    u.page.keyboard.press("Enter")  # on Field
    u.set(m, 0, "weight", ">")
    u.leaf(m, 0).locator('select[aria-label="Operator"]').focus()
    u.page.keyboard.press("Enter")
    u.leaf(m, 0).locator(".ft-values input").focus()
    u.page.keyboard.press("Enter")
    u.page.locator('select[name="dataset"]').focus()
    u.page.keyboard.press("Enter")
    u.page.wait_for_timeout(500)
    assert not u.posts, u.posts


# -- values ---------------------------------------------------------------------


def test_is_empty_only_where_a_value_can_be_missing(ui):
    """G2-8."""
    u = ui()
    m = u.open("metric")
    u.add(m)
    offered = {}
    for f in ("fragile", "maybe", "shipped_on", "due_on", "note", "weight"):
        u.set(m, 0, f)
        offered[f] = "isnull" in u.leaf(m, 0).locator('select[aria-label="Operator"]').evaluate(
            "s => [...s.options].map(o => o.value)"
        )
    assert offered == {
        "fragile": False,
        "maybe": True,
        "shipped_on": False,
        "due_on": True,
        "note": True,
        "weight": False,
    }


def test_a_link_is_picked_by_name_when_names_are_known(ui):
    """V2-9 (names on hand: is any of lists them) and T2-9 (past the list
    ceiling: a row-id box that says so)."""
    u = ui()
    m = u.open("metric")
    u.add(m)
    box = u.set(m, 0, "region", "in").locator("select.ft-multi")
    assert box.locator("option", has_text="Region 7").count() == 1
    u.db()
    region7 = UiRegion.objects.get(name="Region 7").pk
    region9 = UiRegion.objects.get(name="Region 9").pk
    box.select_option(label=["Region 7", "Region 9"])
    assert u.tree() == {"field": "region", "op": "in", "value": [region7, region9]}


def test_a_link_past_the_ceiling_is_found_by_name(ui, admin):
    """T2-9: past the 100-row list ceiling the builder asked for a row id. Now
    a combobox: type part of a name, pick it from the list (keyboard alone),
    and the saved filter stores the id and counts the right rows; reopening
    shows the name again."""
    u = ui()
    m = u.open("metric")
    u.page.fill('input[name="name"]', "UI depot 77")
    u.add(m)
    combo = u.set(m, 0, "depot", "=").locator("[role=combobox]")
    assert combo.get_attribute("aria-expanded") == "false"
    assert "Type part of a name" in u.leaf(m, 0).locator(".ft-hint").inner_text()
    combo.click()
    u.page.keyboard.type("pot 77")
    listbox = u.page.locator("#" + combo.get_attribute("aria-controls"))
    listbox.get_by_role("option", name="Depot 77", exact=True).wait_for()
    assert combo.get_attribute("aria-expanded") == "true"
    assert combo.get_attribute("aria-activedescendant") == listbox.locator("[aria-selected=true]").get_attribute("id")
    u.page.keyboard.press("Enter")
    u.db()
    depot77 = UiDepot.objects.get(name="Depot 77").pk
    assert u.tree() == {"field": "depot", "op": "=", "value": depot77}
    assert combo.input_value() == "Depot 77" and combo.get_attribute("aria-expanded") == "false"
    # Escape closes an open list and keeps focus in the box.
    combo.fill("")
    u.page.keyboard.type("pot 1")
    listbox.locator("[role=option]").first.wait_for()
    u.page.keyboard.press("Escape")
    assert combo.get_attribute("aria-expanded") == "false" and u.active()["role"] == "value"
    u.page.keyboard.press("Escape")  # a second Escape puts the picked name back
    assert combo.input_value() == "Depot 77"
    with u.page.expect_navigation():
        u.page.locator("#mb-form button[type=submit]").first.click()
    u.db()
    metric = Metric.objects.get(name="UI depot 77")
    assert metric.filter_tree == {"field": "depot", "op": "=", "value": depot77}
    from django.test import RequestFactory

    as_admin = RequestFactory().get("/")
    as_admin.user = admin
    assert metric.evaluate(as_admin).value == UiShipment.objects.filter(depot__name="Depot 77").count() == 1
    # Reopened, it reads the name, not the id.
    u.go(f"/smallstack/dashboards/metrics/{metric.pk}/edit/")
    u.page.wait_for_function("() => document.querySelector('#mb-tree [role=combobox]').value === 'Depot 77'")
    # Any of several: each pick becomes a removable chip; the ids are stored.
    u.leaf(m, 0).locator('select[aria-label="Operator"]').select_option("in")
    combo = u.leaf(m, 0).locator("[role=combobox]")
    for name in ("Depot 105", "Depot 3"):
        combo.click()
        u.page.keyboard.type(name)
        u.page.locator("#" + combo.get_attribute("aria-controls")).get_by_role(
            "option", name=name, exact=True
        ).wait_for()
        while u.page.locator("[role=option][aria-selected=true]").inner_text() != name:
            u.page.keyboard.press("ArrowDown")
        u.page.keyboard.press("Enter")
    u.db()
    ids = [UiDepot.objects.get(name=n).pk for n in ("Depot 77", "Depot 105", "Depot 3")]
    assert u.tree() == {"field": "depot", "op": "in", "value": ids}
    assert u.leaf(m, 0).locator(".ft-fk-chip").all_inner_texts() == ["Depot 77 ✕", "Depot 105 ✕", "Depot 3 ✕"]


def test_the_browse_box_finds_a_link_by_name(ui):
    """T2-9 on the dataset browser: the depot box is a combobox; a pick applies
    and the rows are the depot's."""
    u = ui()
    u.go("/smallstack/datasets/browse/ui_shipments/")
    box = u.page.locator("#f-depot")
    assert box.get_attribute("role") == "combobox"
    box.click()
    u.page.keyboard.type("Depot 42")
    u.page.locator("#" + box.get_attribute("aria-controls")).get_by_role(
        "option", name="Depot 42", exact=True
    ).wait_for()
    u.page.keyboard.press("Enter")
    u.page.wait_for_url("**depot=*")
    u.quiet.settle()
    u.db()
    depot = UiDepot.objects.get(name="Depot 42")
    assert f"depot={depot.pk}" in u.page.url
    n = UiShipment.objects.filter(depot=depot).count()
    assert u.page.locator(".ds-count-n").first.inner_text() == str(n)


def test_relative_days_read_in_the_singular(ui):
    """T2-11."""
    u = ui()
    m = u.open("metric")
    u.add(m)
    u.set(m, 0, "shipped_on", "<")
    when = u.leaf(m, 0).locator(".ft-when > select")
    when.select_option("-w")
    assert when.evaluate("s => s.options[s.selectedIndex].text") == "week ago"
    u.leaf(m, 0).locator(".ft-count").fill("3")
    assert when.evaluate("s => s.options[s.selectedIndex].text") == "weeks ago"
    assert u.tree()["value"] == "today-3w"


def test_another_dataset_keeps_the_conditions_it_can_hold(ui):
    """G2-6."""
    u = ui()
    m = u.open("metric")
    u.add(m)
    u.set(m, 0, "priority", "=").locator(".ft-segmented button", has_text="High").click()
    u.add(m)
    u.set(m, 1, "shipped_on", "<").locator(".ft-when > select").select_option("-d")
    u.add(m)
    u.set(m, 2, "fragile", "=").locator(".ft-segmented button", has_text="Yes").click()
    u.page.select_option('select[name="dataset"]', "ui_lite")
    u.page.locator(f"{m} .ft-notice").wait_for()
    assert u.tree() == {
        "and": [
            {"field": "priority", "op": "=", "value": "high"},
            {"field": "shipped_on", "op": "<", "value": "today-30d"},
        ]
    }
    assert "Fragile" in u.page.locator(f"{m} .ft-notice").inner_text()


def test_stored_values_reopen_as_they_were(ui):
    """T2-4, T2-13, G2-7, G2-5."""
    u = ui()
    m = u.edit_metric({"field": "priority", "op": "=", "value": "urgent"})
    assert u.page.locator(f"{m} .ft-segmented button[aria-pressed=true]").all_inner_texts() == ["urgent (not a value)"]
    u.edit_metric({"field": "fragile", "op": "=", "value": "yes"})
    assert u.page.locator(f"{m} .ft-segmented button[aria-pressed=true]").all_inner_texts() == ["Yes"]
    u.edit_metric({"field": "stage", "op": "=", "value": "zzz"})
    assert (
        u.leaf(m, 0).locator(".ft-values select").evaluate("s => s.options[s.selectedIndex].text")
        == "zzz (not a value)"
    )
    u.edit_metric({"field": "note", "op": "in", "value": ["call ahead", "fragile stuff"]})
    assert "fragile stuff (no rows yet)" in u.leaf(m, 0).locator(".ft-chips").inner_text()
    other = u.leaf(m, 0).locator(".ft-other")
    other.fill("door bell")
    other.press("Enter")
    assert u.tree()["value"] == ["call ahead", "fragile stuff", "door bell"] and u.active()["role"] == "other"
    u.edit_metric({"field": "shipped_on", "op": "between", "value": "today", "value2": "today-30d"})
    hint = u.leaf(m, 0).locator(".ft-hint")
    assert "after the second" in hint.inner_text()
    hint.locator("button", has_text="Swap").click()
    assert (u.tree()["value"], u.tree()["value2"]) == ("today-30d", "today")
    u.edit_metric({"field": "pickup_time", "op": "between", "value": "17:00", "value2": "07:00"})
    assert "Overnight" in u.leaf(m, 0).locator(".ft-hint").inner_text()
    assert not u.errors, u.errors


@pytest.mark.parametrize(
    "profile_zone,browser_zone",
    [
        (None, "Asia/Tokyo"),  # G2-4, V2-7: the browser's zone isn't the site's
        ("Asia/Tokyo", "Europe/London"),  # W1-1: nor is the viewer's profile zone (the active zone)
    ],
)
def test_a_zoned_datetime_shows_and_saves_in_the_site_zone(ui, admin, settings, profile_zone, browser_zone):
    """…Z reopened in the browser's zone while "Reads as" used the site's, and
    an edit saved a naive value hours off (V2-7). Then the schema named the
    ACTIVE zone, which a browser session sets to the viewer's profile, so with a
    Tokyo profile the box showed 02:00 the next day and saving it moved the
    filter 14 hours (W1-1). The box is the site's wall time, whatever the
    browser's or the profile's zone, and saving it back keeps the instant."""
    import zoneinfo

    site = zoneinfo.ZoneInfo(settings.TIME_ZONE)
    assert settings.TIME_ZONE not in (profile_zone, browser_zone) and profile_zone != browser_zone
    if profile_zone:
        admin.profile.timezone = profile_zone
        admin.profile.save()
    stored = "2026-12-05T17:00:00Z"
    instant = datetime(2026, 12, 5, 17, 0, tzinfo=timezone.UTC)
    u = ui(tz=browser_zone)
    m = u.edit_metric({"field": "created_at", "op": ">", "value": stored})
    box = u.leaf(m, 0).locator('input[type="datetime-local"]')
    expected = instant.astimezone(site).strftime("%Y-%m-%dT%H:%M")
    assert box.input_value() == expected
    u.page.locator("#mb-tree-summary").filter(has_text="Reads as").wait_for()
    assert expected.replace("T", " ") in u.page.locator("#mb-tree-summary").inner_text()
    # Edit it (the same wall time typed back) and save: the instant must not move.
    box.fill(expected)
    saved = u.tree()["value"]
    assert datetime.fromisoformat(saved).replace(tzinfo=site) == instant, saved
    u.db()
    metric = Metric.objects.latest("pk")
    with u.page.expect_navigation():
        u.page.locator("#mb-form button[type=submit]").first.click()
    u.db()
    metric.refresh_from_db()
    value = metric.filter_tree["value"]
    assert value != stored, "the edit wasn't saved"
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert (parsed if parsed.tzinfo else parsed.replace(tzinfo=site)) == instant, value


def test_an_unreadable_filter_does_not_read_as_all_rows(ui):
    """V2-12."""
    u = ui()
    u.edit_metric({"field": "priority", "op": "=", "value": "urgent"})
    u.page.locator("#mb-tree-summary").filter(has_text="Reads as").wait_for()
    assert "All rows" not in u.page.locator("#mb-summary").inner_text()
    assert "All rows" not in u.page.locator("#mb-tree-summary").inner_text()


# -- T2-6, T2-11: the browse page and Make a metric -----------------------------


IDLE_JS = "() => !document.querySelector('.htmx-request, .htmx-swapping, .htmx-settling')"


def test_make_a_metric_redraws_without_eval_and_tab_leaves_name(ui):
    """T2-6, and the intermittent half of it: the name had `autofocus`, which
    htmx applies in its settle step, a beat after the form is on the page. A
    Tab in that beat was pulled back to Name. Now the name is focused as the
    body arrives, and Tab out of it stays out. Every wait is on htmx being
    idle (no request, swap or settle in flight), not on a clock."""
    u = ui()
    u.go("/smallstack/datasets/browse/ui_shipments/?status=open")
    u.page.get_by_role("button", name="Make a metric").first.click()
    name = u.page.locator("#mq-name")
    name.wait_for()
    # Focused the moment it's there (before htmx settles), so typing goes in.
    assert u.page.evaluate("() => document.activeElement.id") == "mq-name"
    gets: list[str] = []
    u.page.on("request", lambda r: gets.append(r.url) if "/metrics/quick" in r.url and r.method == "GET" else None)
    u.page.keyboard.press("ControlOrMeta+a")  # the suggested name, replaced by typing
    u.page.keyboard.type("UI modal")
    u.page.keyboard.press("Tab")
    u.page.wait_for_function(IDLE_JS)
    assert u.page.evaluate("() => document.activeElement.id") == "mq-agg" and not gets
    with u.page.expect_response(lambda r: "/metrics/quick" in r.url and r.request.method == "GET"):
        u.page.locator("#mq-agg").select_option("distinct")
    u.page.wait_for_function(IDLE_JS)
    assert len(gets) == 1
    assert u.page.evaluate("() => [document.activeElement.id, document.querySelector('#mq-name').value]") == [
        "mq-agg",
        "UI modal",
    ]
    assert not u.errors, u.errors


def test_reopening_make_a_metric_never_shows_the_abandoned_form(ui):
    """X2-2: reopened on the same page, the modal showed the previous, abandoned
    form for 25-50ms until the new one swapped in; a quick fill and Tab went
    into the old one and the typing was lost (9 of 10). The body is emptied to
    "Loading…" before the request, and only the fresh form takes focus."""
    u = ui()
    u.go("/smallstack/datasets/browse/ui_shipments/?status=open")
    opener = u.page.get_by_role("button", name="Make a metric").first
    for i in range(4):
        opener.click()
        # At once, before the response can land: last time's form isn't on show.
        shown = u.page.locator("#stat-modal-body #mq-name").evaluate_all("es => es.map(e => e.value)")
        assert f"typed {i - 1}" not in shown, shown
        u.page.locator("#mq-name").wait_for()
        u.page.keyboard.press("ControlOrMeta+a")
        u.page.keyboard.type(f"typed {i}")
        u.page.keyboard.press("Tab")
        u.quiet.settle()
        assert u.page.evaluate(
            "() => [document.activeElement.id, document.querySelector('#mq-name').value,"
            " document.querySelectorAll('#mq-name').length]"
        ) == ["mq-agg", f"typed {i}", 1], f"opening {i + 1}"
        u.page.keyboard.press("Escape")
        u.page.wait_for_function("() => !document.querySelector('#stat-modal').classList.contains('open')")


def test_browse_reads_as_follows_the_live_apply(ui):
    u = ui()
    m = u.open("browse")
    u.add(m)
    u.set(m, 0, "priority", "=").locator(".ft-segmented button", has_text="High").click()
    u.page.locator("#ds-tree-reading").filter(has_text="Priority").wait_for()
    u.add(m)
    u.set(m, 1, "status", "in")
    u.page.wait_for_timeout(1000)
    assert not u.page.locator("#ds-tree-error").is_visible()


def test_a_depot_past_the_first_5000_is_found_by_name(ui):
    """Z1-6: with the label's fields known (UiDepot.label_fields) the search is
    a database query, so "Depot 5100", past the first 5,000 referenced depots,
    is found by its name and picked."""
    u = ui()
    m = u.open("metric")
    u.add(m)
    combo = u.set(m, 0, "depot", "=").locator("[role=combobox]")
    assert combo.get_attribute("placeholder") == "type part of a name…"
    combo.click()
    u.page.keyboard.type("depot 5100")
    u.page.locator("#" + combo.get_attribute("aria-controls")).get_by_role(
        "option", name="Depot 5100", exact=True
    ).wait_for()
    u.page.keyboard.press("Enter")
    u.db()
    assert u.tree() == {"field": "depot", "op": "=", "value": UiDepot.objects.get(name="Depot 5100").pk}


def test_without_label_fields_the_box_says_names_cant_be_searched(ui, monkeypatch):
    """Z1-6: where nobody has said which fields a label is made of and there
    are more rows than one search reads, the box says names can't be searched
    for this column and takes the row's id, which finds it."""
    from apps.datasets import core

    monkeypatch.delattr(UiDepot, "label_fields")
    monkeypatch.setattr(core.Dataset, "RELATED_SCAN_MAX", 50)
    u = ui()
    m = u.open("metric")
    u.add(m)
    leaf = u.set(m, 0, "depot", "=")
    combo = leaf.locator("[role=combobox]")
    note = leaf.locator(".ft-combo-more")
    assert note.is_visible() and "Names can't be searched for this column" in note.inner_text()
    assert combo.get_attribute("placeholder") == "row id"
    assert combo.get_attribute("aria-describedby") == note.get_attribute("id")
    assert "Type a row's id" in leaf.locator(".ft-hint").inner_text()
    u.db()
    depot = UiDepot.objects.get(name="Depot 4321")
    combo.click()
    u.page.keyboard.type(str(depot.pk))
    u.page.locator("#" + combo.get_attribute("aria-controls")).get_by_role(
        "option", name="Depot 4321", exact=True
    ).wait_for()
    u.page.keyboard.press("Enter")
    assert u.tree() == {"field": "depot", "op": "=", "value": depot.pk}
