"""Finding a linked row by its name (Test Lab evaluation 49, round 3, T2-9).

A foreign-key column past the dropdown ceiling used to be a bare row-id box.
Its filter now advertises ``schema()["filters"][…]["search"]``, a JSON
endpoint the condition builder and the browse box query as you type. Every
test drives that endpoint over HTTP, as the page does: who may ask, what it
may list (only rows the dataset's rows reference *for this viewer*), never a
secret column, and a cap on the answer. It matches the label it returns
(and the id), never another column of the linked row.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.activity.models import RequestLog
from apps.datasets import core
from apps.datasets.registry import dataset, unregister

pytestmark = pytest.mark.django_db

User = get_user_model()
KEY = "t_fk_search"


@pytest.fixture
def mine_ds(db):
    """Request logs, scoped per viewer: a superuser sees every row, anyone else
    only the rows they made. Its ``user`` column links to accounts."""

    @dataset(KEY, label="FK search probe", filterable=["user", "method"], access="auth")
    def _ds(request=None):
        qs = RequestLog.objects.all()
        user = getattr(request, "user", None)
        if user is not None and not user.is_superuser:
            qs = qs.filter(user=user)
        return qs

    yield core.get_dataset(KEY)
    unregister(KEY)


def _log(user):
    return RequestLog.objects.create(path="/x", method="GET", status_code=200, user=user, response_time_ms=1)


def _search(client, **params):
    return client.get(reverse("datasets:filter-search", args=[KEY, params.pop("field", "user")]), params)


def test_the_schema_advertises_the_search_past_the_ceiling(client, mine_ds, monkeypatch):
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    for i in range(3):
        _log(User.objects.create_user(f"person{i}", password="pw"))
    client.force_login(admin)
    url = reverse("dashboards_api_dataset_schema", args=[KEY])
    # Under the ceiling: a dropdown of names, no search.
    f = {x["name"]: x for x in client.get(url).json()["filters"]}
    assert f["user"].get("choices") and "search" not in f["user"]
    # Past it: no list, and where to search instead.
    monkeypatch.setattr(core.Dataset, "_FK_CHOICE_MAX", 2)
    f = {x["name"]: x for x in client.get(url).json()["filters"]}
    assert not f["user"].get("choices")
    assert f["user"]["search"] == reverse("datasets:filter-search", args=[KEY, "user"])
    assert "search" not in f["method"]


def test_search_finds_linked_rows_by_name_and_reads_ids_back(client, mine_ds):
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    alice = User.objects.create_user("alice_w", password="pw", email="alice@example.com")
    bob = User.objects.create_user("bob_w", password="pw")
    for u in (alice, bob):
        _log(u)
    client.force_login(admin)
    resp = _search(client, q="ALICE")
    assert resp.status_code == 200
    assert resp.json() == {"results": [{"value": str(alice.pk), "label": str(alice)}], "by": "name", "partial": False}
    # By id too (a typed number), and ?id= reads labels back for stored ids.
    assert [r["value"] for r in _search(client, q=str(bob.pk)).json()["results"]] == [str(bob.pk)]
    got = _search(client, id=f"{alice.pk},{bob.pk}").json()["results"]
    assert {r["value"]: r["label"] for r in got} == {str(alice.pk): str(alice), str(bob.pk): str(bob)}
    assert _search(client, q="").json()["results"] == []


def test_search_lists_only_rows_the_viewers_rows_reference(client, mine_ds):
    """A linked row nobody's rows point at isn't listed, and neither is one
    only another viewer's rows point at: the search can't enumerate a table."""
    viewer = User.objects.create_user("viewer_w", password="pw", is_staff=True)
    other = User.objects.create_user("other_w", password="pw")
    User.objects.create_user("lonely_w", password="pw")  # referenced by no row at all
    _log(viewer)
    _log(other)
    client.force_login(viewer)
    assert [r["label"] for r in _search(client, q="_w").json()["results"]] == [str(viewer)]
    assert _search(client, id=str(other.pk)).json()["results"] == []


def test_a_secret_column_is_never_searched(client, mine_ds):
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    _log(admin)
    client.force_login(admin)
    hashed = User.objects.get(pk=admin.pk).password
    assert hashed and _search(client, q=hashed[:8]).json()["results"] == []


def test_the_answer_is_capped(client, mine_ds):
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    for i in range(core.Dataset.RELATED_SEARCH_MAX + 7):
        _log(User.objects.create_user(f"many{i:02d}", password="pw"))
    client.force_login(admin)
    assert len(_search(client, q="many").json()["results"]) == core.Dataset.RELATED_SEARCH_MAX


def test_who_may_ask(client, mine_ds):
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    _log(admin)
    # Signed out: refused, nothing listed.
    resp = _search(client, q="fk")
    assert resp.status_code == 401 and "results" not in resp.json()
    # A dataset this viewer can't read answers as unknown.
    unregister(KEY)

    @dataset(KEY, label="staff only", filterable=["user"])
    def _staff_only(request=None):
        return RequestLog.objects.all()

    plain = User.objects.create_user("plain_w", password="pw")
    client.force_login(plain)
    assert _search(client, q="fk").status_code == 404
    assert (
        client.get(reverse("datasets:filter-search", args=["no_such_dataset", "user"]), {"q": "x"}).status_code == 404
    )
    # Not a linked column, or not one you may filter on: a plain 400.
    client.force_login(admin)
    assert _search(client, field="method", q="GET").status_code == 400
    assert _search(client, field="path", q="x").status_code == 400


def test_only_what_is_shown_can_match(client, mine_ds):
    """A search must not be an oracle: typing part of a hidden column (an
    email) would confirm what it holds although only the label comes back.
    It matches the label the viewer is shown, and the id, nothing else."""
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    zed = User.objects.create_user("zed_w", password="pw", email="quixotic.mailbox@example.org")
    _log(zed)
    client.force_login(admin)
    assert "mailbox" not in str(zed)
    for part in ("quixotic", "mailbox", "example.org"):
        assert _search(client, q=part).json()["results"] == [], part
    assert [r["value"] for r in _search(client, q="zed").json()["results"]] == [str(zed.pk)]


def test_declared_label_fields_narrow_but_never_widen(client, db):
    """search_labels names the fields a label is made of, so the database
    narrows the rows read; each match is still checked against its label, so a
    hidden field declared by mistake can't be searched either."""
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    zed = User.objects.create_user("zed_w", password="pw", email="quixotic.mailbox@example.org")
    _log(zed)

    @dataset(KEY, filterable=["user"], search_labels={"user": ["username", "email"]})
    def _ds(request=None):
        return RequestLog.objects.all()

    try:
        client.force_login(admin)
        assert [r["label"] for r in _search(client, q="ZED").json()["results"]] == [str(zed)]
        assert _search(client, q="mailbox").json()["results"] == []
    finally:
        unregister(KEY)


def test_a_row_past_the_first_5000_is_found_by_its_name(client, mine_ds):
    """Z1-6: the label search read at most 5,000 linked rows, so a row past
    them couldn't be found by name. With the label's fields known (accounts:
    the username, labels.FRAMEWORK_LABEL_FIELDS) it is a database query and
    reaches every row; the label recheck still stands."""
    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    n = core.Dataset.RELATED_SCAN_MAX + 50
    User.objects.bulk_create([User(username=f"bulk{i:05d}", email=f"bulk{i:05d}.hidden@example.org") for i in range(n)])
    people = list(User.objects.filter(username__startswith="bulk").order_by("pk"))
    RequestLog.objects.bulk_create(
        [RequestLog(path="/x", method="GET", status_code=200, user=u, response_time_ms=1) for u in people]
    )
    last = people[-1]
    assert people.index(last) >= core.Dataset.RELATED_SCAN_MAX
    client.force_login(admin)
    answer = _search(client, q=last.username.upper()).json()
    assert [r["value"] for r in answer["results"]] == [str(last.pk)]
    assert answer["by"] == "name" and answer["partial"] is False
    # The hidden email still finds nothing, past the first 5,000 too.
    assert _search(client, q=f"{last.username}.hidden").json()["results"] == []


def test_without_label_fields_a_long_table_says_names_cant_be_searched(client, mine_ds, monkeypatch):
    """Where nobody has said which fields a label is made of, the search reads
    at most RELATED_SCAN_MAX labels; past that it says names can't be searched
    for this column ("by": "id", and the schema's search_by) and an id still
    finds its row."""
    from apps.datasets import labels

    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    for i in range(5):
        _log(User.objects.create_user(f"row{i}", password="pw"))
    monkeypatch.delitem(labels.FRAMEWORK_LABEL_FIELDS, "accounts.User")
    monkeypatch.setattr(core.Dataset, "RELATED_SCAN_MAX", 3)
    monkeypatch.setattr(core.Dataset, "_FK_CHOICE_MAX", 2)
    client.force_login(admin)
    answer = _search(client, q="row4").json()
    assert answer["by"] == "id" and answer["partial"] is True
    row4 = User.objects.get(username="row4")
    assert [r["label"] for r in _search(client, q=str(row4.pk)).json()["results"]] == ["row4"]
    f = {x["name"]: x for x in client.get(reverse("dashboards_api_dataset_schema", args=[KEY])).json()["filters"]}
    assert f["user"]["search_by"] == "id"
    # Few enough rows to read every label: names work without label fields.
    monkeypatch.setattr(core.Dataset, "RELATED_SCAN_MAX", 50)
    assert _search(client, q="row4").json()["by"] == "name"
    assert [r["label"] for r in _search(client, q="row4").json()["results"]] == ["row4"]


def test_every_shipped_link_column_knows_its_label_fields(db):
    """Every foreign key a shipped dataset filters on links to a model whose
    label fields are known, so a name finds its row however long the table,
    and each declared field really is part of that model."""
    from apps.datasets.framework import is_framework_dataset
    from apps.datasets.labels import label_fields_for
    from apps.datasets.registry import _dataset_registry

    missing = []
    for key in sorted(_dataset_registry):
        if not is_framework_dataset(key):
            continue
        ds = core.get_dataset(key)
        for col in sorted(ds.fk_column_names() & set(ds.filter_field_names())):
            related = ds.model._meta.get_field(col).related_model
            fields = label_fields_for(related, (ds.dfn.search_labels or {}).get(col))
            if not fields:
                missing.append(f"{key}.{col} -> {related._meta.label}")
            for f in fields:
                related._default_manager.filter(**{f"{f}__icontains": "x"}).exists()  # a real lookup
    assert not missing, missing


def test_a_label_built_from_several_fields_is_found_as_shown(client, db):
    """Q1-4: an API token reads "<name> (<prefix>…) — <user>". Typed exactly as
    shown it found nothing (no one field holds all of it), though each part
    did. Each word must be in one of the label's fields; the decoration ("(",
    "…", "—") narrows nothing; the label recheck stands, so a hidden field (the
    description, the key's hash) still never matches."""
    from apps.smallstack.models import APIToken

    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    owner = User.objects.create_user("ann_w", password="pw")
    token = APIToken.objects.create(
        name="Deploy key", prefix="ab12cd34", hashed_key="f" * 64, user=owner, description="quixotic hidden note"
    )
    other = APIToken.objects.create(name="Deploy bot", prefix="zz99yy88", hashed_key="e" * 64, user=admin)
    for t in (token, other):
        RequestLog.objects.create(path="/x", method="GET", status_code=200, api_token=t, response_time_ms=1)

    @dataset(KEY, filterable=["api_token"])
    def _ds(request=None):
        return RequestLog.objects.all()

    try:
        client.force_login(admin)
        shown = str(token)
        assert shown == "Deploy key (ab12cd34…) — ann_w"
        for typed in (shown, shown.upper(), "Deploy key (ab12", "key (ab12cd34…) — ann"):
            got = _search(client, field="api_token", q=typed).json()["results"]
            assert [r["value"] for r in got] == [str(token.pk)], typed
        # Each part alone still works; a part of two tokens finds both.
        assert len(_search(client, field="api_token", q="Deploy").json()["results"]) == 2
        # Never a field the label doesn't show.
        for hidden in ("quixotic", "hidden note", "ffffffff"):
            assert _search(client, field="api_token", q=hidden).json()["results"] == [], hidden
        # Words in the label but not in that order or not together aren't the label.
        assert _search(client, field="api_token", q="ann_w Deploy").json()["results"] == []
    finally:
        unregister(KEY)


def test_decoration_is_judged_among_the_rows_already_matched(client, db):
    """Q2: a runbook document reads "<title> (v<version>)". "Guide (v3)" typed
    as shown found nothing when another document's title held "v3": the "v3"
    was checked against every row, so it narrowed to that other document. Each
    word now narrows the rows the earlier words matched; a partly typed last
    word ("Guide (v") works while typing."""
    from apps.runbook.models import Document
    from apps.runbook.tests._factory import make_document

    admin = User.objects.create_superuser("fk_admin", "a@example.com", "pw")
    guide = make_document(title="Guide", description="quixotic hidden note")
    other = make_document(title="Release v3 notes")
    Document.objects.filter(pk=guide.pk).update(version=3)
    guide.refresh_from_db()
    assert str(guide) == "Guide (v3)" and "v3" in str(other)
    client.force_login(admin)

    def find(q):
        url = reverse("datasets:filter-search", args=["smallstack_runbook_document_versions", "document"])
        return [r["value"] for r in client.get(url, {"q": q}).json()["results"]]

    for typed in ("Guide (v3)", "guide (V3)", "Guide (v", "Guide (", "Gui"):
        assert find(typed) == [str(guide.pk)], typed
    assert find("Release v3") == [str(other.pk)]
    # A word that is only the label's decoration can't be searched by itself
    # (no field holds it): "v3" alone finds the title that has it, not Guide.
    assert find("v3") == [str(other.pk)]
    # Never a field the label doesn't show.
    assert find("quixotic") == [] and find("Guide hidden") == []


def test_the_shipped_requests_browse_bar_never_holds_only_all(client, db):
    """Evaluation 55 round 2 (T2-9 carried): a link to more than 30 rows had a
    browse dropdown holding only "All". On the shipped requests dataset: 40
    people is a dropdown of their names; 130 is the type-to-find box, by name,
    whose search finds the 125th."""
    import re

    admin = User.objects.create_superuser("t29-admin", "t29@example.com", "pw")
    people = [User.objects.create_user(f"t29p{i:03d}", password="pw") for i in range(130)]
    for person in people[:40]:
        _log(person)
    client.force_login(admin)
    url = reverse("datasets:browse", args=["smallstack_requests"])
    html = client.get(url).content.decode()
    box = html[html.find('id="f-user"') : html.find("</select>", html.find('id="f-user"'))]
    assert box.startswith('id="f-user"') and "<select" in html[html.find('id="f-user"') - 30 : html.find('id="f-user"')]
    assert "t29p039" in box and len(re.findall(r"<option", box)) >= 41
    for person in people[40:]:
        _log(person)
    html = client.get(url).content.decode()
    tag = re.search(r'<input id="f-user"[^>]*>', html)
    assert tag and 'data-fk-search-by="name"' in tag.group(0)
    search = re.search(r'data-fk-search="([^"]+)"', tag.group(0)).group(1)
    answer = client.get(search, {"q": "t29p124"}).json()
    assert [r["label"] for r in answer["results"]] == ["t29p124"] and answer["partial"] is False
