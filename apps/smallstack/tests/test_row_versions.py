"""Edits that don't overwrite each other (row_versions.py).

A writer that read a row's version sends it back with its change: REST in
``If-Match`` (the detail's ``ETag``), MCP as ``if_version`` (``row_version`` in
results), ``sc`` as ``--if-version``, the browser's edit form as a hidden input.
The write is made only while the row is still at that version; otherwise it's
refused and nothing is saved. Sending no version writes as before. Bookkeeping a
row's use rewrites (``row_version_ignore``) doesn't count as a change.
"""

from __future__ import annotations

import json
import re
from datetime import date
from html.parser import HTMLParser
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.urls import reverse

from apps.calendar.models import Event
from apps.smallstack import row_versions
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db

User = get_user_model()
API = "/smallstack/api/calendar/events/"


@pytest.fixture
def staff(client):
    user = User.objects.create_user("rv-staff", password="pw-123456", is_staff=True)
    client.force_login(user)
    return user


@pytest.fixture
def event(staff):
    return Event.objects.create(title="Release", start_date=date(2026, 4, 14), created_by=staff)


def _someone_else_edits(event):
    Event.objects.filter(pk=event.pk).update(title="Release (moved)")


def _patch(client, event, body, **headers):
    return client.patch(f"{API}{event.pk}/", data=json.dumps(body), content_type="application/json", **headers)


# -- the version itself ---------------------------------------------------------------


def test_the_version_moves_with_any_stored_change_and_only_then(event):
    before = row_versions.version_of(event)
    assert len(before) == 32 and before == row_versions.version_of(Event.objects.get(pk=event.pk))
    event.title = "unsaved"
    assert row_versions.version_of(event) == before  # read from the row, not the instance
    _someone_else_edits(event)
    assert row_versions.version_of(event) != before


def test_bookkeeping_a_row_rewrites_as_it_is_used_is_not_a_change(staff):
    token, _raw = APIToken.create_token(user=staff, name="t", access_level="auth")
    before = row_versions.version_of(token)
    APIToken.objects.filter(pk=token.pk).update(request_count=9)
    assert row_versions.version_of(token) == before
    APIToken.objects.filter(pk=token.pk).update(name="renamed")
    assert row_versions.version_of(token) != before


def test_an_accounts_sign_in_is_not_a_change(staff):
    from django.utils import timezone

    before = row_versions.version_of(staff)
    User.objects.filter(pk=staff.pk).update(last_login=timezone.now())
    assert row_versions.version_of(staff) == before


def test_if_match_parsing():
    assert row_versions.parse_if_match(None) is None
    assert row_versions.parse_if_match("") == [] and row_versions.parse_if_match("   ") == []
    assert row_versions.parse_if_match('"a", W/"b"') == ["a", "b"]
    assert row_versions.parse_if_match("*") == ["*"]


# -- REST ---------------------------------------------------------------------------------


def test_rest_detail_carries_the_version_as_its_etag(client, event):
    resp = client.get(f"{API}{event.pk}/")
    assert resp["ETag"] == f'"{row_versions.version_of(event)}"'


def test_rest_write_with_the_version_read_succeeds_and_returns_the_new_one(client, event):
    etag = client.get(f"{API}{event.pk}/")["ETag"]
    resp = _patch(client, event, {"title": "Release 2"}, HTTP_IF_MATCH=etag)
    assert resp.status_code == 200, resp.content
    event.refresh_from_db()
    assert event.title == "Release 2" and resp["ETag"] == f'"{row_versions.version_of(event)}"' != etag


def test_rest_write_after_someone_else_saved_is_refused(client, event):
    etag = client.get(f"{API}{event.pk}/")["ETag"]
    _someone_else_edits(event)
    resp = _patch(client, event, {"title": "Mine"}, HTTP_IF_MATCH=etag)
    assert resp.status_code == 412 and resp.json()["code"] == "conflict"
    assert "changed since you read it" in resp.json()["errors"]["__all__"][0]
    assert resp["ETag"] == f'"{row_versions.version_of(event)}"'  # what to re-read against
    event.refresh_from_db()
    assert event.title == "Release (moved)"  # theirs stands


def test_rest_write_without_if_match_works_as_before(client, event):
    _someone_else_edits(event)
    assert _patch(client, event, {"title": "Mine"}).status_code == 200


def test_rest_if_match_star_needs_only_the_row(client, event):
    _someone_else_edits(event)
    assert _patch(client, event, {"title": "Mine"}, HTTP_IF_MATCH="*").status_code == 200


def test_rest_if_match_naming_no_version_fails_closed(client, event):
    """T3-5: an empty entity tag never matches; it mustn't turn the check off."""
    assert row_versions.parse_if_match('""') == [] and row_versions.parse_if_match(" , ") == []
    for header in ('""', ",", '"", ""'):
        resp = _patch(client, event, {"title": "Mine"}, HTTP_IF_MATCH=header)
        assert resp.status_code == 412 and resp.json()["code"] == "conflict", header
        assert client.delete(f"{API}{event.pk}/", HTTP_IF_MATCH=header).status_code == 412
    event.refresh_from_db()
    assert event.title == "Release"


def test_if_match_is_read_strictly(client, event):
    """G1-7: a present but blank header, a quoted "*" and W/* each fail (RFC 9110);
    only a bare * is the wildcard."""
    for header in ("   ", '"*"', "W/*", '"a", *'):
        resp = _patch(client, event, {"title": "Mine"}, HTTP_IF_MATCH=header)
        assert resp.status_code == 412, header
    event.refresh_from_db()
    assert event.title == "Release"
    etag = client.get(f"{API}{event.pk}/")["ETag"]
    assert _patch(client, event, {"title": "Mine"}, HTTP_IF_MATCH=f"W/{etag}").status_code == 200  # weak taken
    assert _patch(client, event, {"title": "Again"}, HTTP_IF_MATCH="*").status_code == 200


def test_rest_delete_checks_it_too(client, event):
    etag = client.get(f"{API}{event.pk}/")["ETag"]
    _someone_else_edits(event)
    assert client.delete(f"{API}{event.pk}/", HTTP_IF_MATCH=etag).status_code == 412
    assert Event.objects.filter(pk=event.pk).exists()
    fresh = client.get(f"{API}{event.pk}/")["ETag"]
    assert client.delete(f"{API}{event.pk}/", HTTP_IF_MATCH=fresh).status_code == 204


def test_the_openapi_spec_describes_it():
    from apps.smallstack.api import build_served_spec

    op = build_served_spec()["paths"]["/smallstack/api/calendar/events/{id}/"]
    assert "ETag" in op["get"]["responses"]["200"]["headers"]
    assert any(p["name"] == "If-Match" for p in op["patch"]["parameters"]) and "412" in op["patch"]["responses"]
    assert "412" in op["delete"]["responses"]


# -- MCP ------------------------------------------------------------------------------------


def _tool(name, args, user):
    from apps.mcp.server import TOOL_HANDLERS, ToolContext, reset_context, set_context

    token = set_context(ToolContext(user=user, token=None))
    try:
        return TOOL_HANDLERS[name](args)
    finally:
        reset_context(token)


def test_mcp_returns_the_version_and_honours_if_version(staff, event):
    got = _tool("get_event", {"id": event.pk}, staff)
    assert got[row_versions.RESULT_KEY] == row_versions.version_of(event)
    updated = _tool("update_event", {"id": event.pk, "title": "R2", "if_version": got["row_version"]}, staff)
    assert updated["title"] == "R2" and updated["row_version"] != got["row_version"]
    _someone_else_edits(event)
    out = _tool("update_event", {"id": event.pk, "title": "R3", "if_version": updated["row_version"]}, staff)
    assert out["error"]["code"] == "conflict" and row_versions.version_of(event) in out["error"]["message"]
    event.refresh_from_db()
    assert event.title == "Release (moved)"
    out = _tool("delete_event", {"id": event.pk, "if_version": updated["row_version"]}, staff)
    assert out["error"]["code"] == "conflict" and Event.objects.filter(pk=event.pk).exists()


def test_mcp_tools_declare_it():
    from apps.mcp.server import TOOL_REGISTRY

    assert "if_version" in TOOL_REGISTRY["update_event"].input_schema["properties"]
    assert "if_version" in TOOL_REGISTRY["delete_event"].input_schema["properties"]
    assert "if_version" not in TOOL_REGISTRY["get_event"].input_schema["properties"]
    assert "row_version" in TOOL_REGISTRY["get_event"].output_schema["properties"]


# -- sc ----------------------------------------------------------------------------------------


def test_sc_get_prints_it_and_set_and_rm_take_it(staff, event):
    out = StringIO()
    call_command("sc", "get", "calendar/events", str(event.pk), "--json", stdout=out)
    version = json.loads(out.getvalue())["row_version"]
    me = f"--user={staff.username}"
    call_command(
        "sc", "set", "calendar/events", str(event.pk), "--title=R2", f"--if-version={version}", me, stdout=StringIO()
    )
    with pytest.raises(CommandError, match="changed since you read it"):
        call_command("sc", "set", "calendar/events", str(event.pk), "--title=R3", f"--if-version={version}", me)
    with pytest.raises(CommandError, match="changed since you read it"):
        call_command("sc", "rm", "calendar/events", str(event.pk), "--force", f"--if-version={version}", me)
    event.refresh_from_db()
    assert event.title == "R2"


# -- the browser's edit form ----------------------------------------------------------------------


def _form(event, **changes):
    data = {
        "title": event.title,
        "start_date": "2026-04-14",
        "all_day": "on",
        "visibility": event.visibility,
        "category": event.category,
        "repeat": event.repeat,
    }
    data.update(changes)
    return data


def test_the_edit_form_carries_the_version_it_was_opened_at(client, event):
    html = client.get(reverse("calendar/events-update", kwargs={"pk": event.pk})).content.decode()
    assert f'name="_row_version" value="{row_versions.version_of(event)}"' in html
    create = client.get(reverse("calendar/events-create")).content.decode()
    assert "_row_version" not in create


def test_saving_the_form_after_someone_else_did_is_refused(client, event):
    version = row_versions.version_of(event)
    url = reverse("calendar/events-update", kwargs={"pk": event.pk})
    _someone_else_edits(event)
    resp = client.post(url, _form(event, title="Mine", _row_version=version))
    assert resp.status_code == 200  # the form again, not a redirect
    html = resp.content.decode()
    assert "Someone saved this since you opened it" in html and "Reload this page" in html
    assert f'value="{version}"' in html  # still the version first read: a resubmit is refused too
    event.refresh_from_db()
    assert event.title == "Release (moved)"
    fresh = row_versions.version_of(event)
    resp = client.post(url, _form(event, title="Mine", _row_version=fresh))
    assert resp.status_code == 302
    event.refresh_from_db()
    assert event.title == "Mine"


# -- every edit form carries it (T3-1) ------------------------------------------------------------
#
# The version check runs only when the form posts ``_row_version`` back: a CRUDView
# with an edit template (or form display) of its own that leaves the hidden input
# out saves over whatever an agent wrote meanwhile, with no word. This walks every
# routed edit view and reads its templates, so a new custom form can't miss it.

_FORM_RE = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.S | re.I)
_TAG_RE = re.compile(r"""\{%\s*(include|extends)\s+["']([^"']+)["'][^%]*%\}""")
#: A form that carries the version: the hidden input, or the dashboards' own
#: ``opened`` merge (a field left as it was opened keeps what's stored now).
_CARRIES = ("row_version_input", 'name="opened"')


def _expanded(name: str, depth: int = 0) -> str:
    """The template's source with its literal includes and parents inlined."""
    from django.template.loader import get_template

    source = get_template(name).template.source
    if depth > 6:
        return source

    def inline(match):
        try:
            return _expanded(match.group(2), depth + 1)
        except Exception:  # a dynamic or missing name: leave the tag as is
            return match.group(0)

    return _TAG_RE.sub(inline, source)


def _posts_to_itself(attrs: str) -> bool:
    if not re.search(r"""method\s*=\s*["']?post""", attrs, re.I):
        return False
    action = re.search(r"""\baction\s*=\s*["']([^"']*)["']""", attrs, re.I)
    return action is None or action.group(1) == ""


def _edit_views():
    from django.urls import URLPattern, URLResolver, get_resolver

    from apps.smallstack.crud import _CRUDUpdateBase

    def walk(patterns):
        for p in patterns:
            if isinstance(p, URLResolver):
                yield from walk(p.url_patterns)
            elif isinstance(p, URLPattern):
                view_class = getattr(p.callback, "view_class", None)
                if view_class and issubclass(view_class, _CRUDUpdateBase):
                    yield view_class

    seen = {}
    for view_class in walk(get_resolver().url_patterns):
        seen.setdefault(view_class.crud_config, view_class)
    return seen


def _edit_templates(config) -> list[str]:
    from django.template.loader import select_template

    names = [select_template(config._get_template_names("edit")).template.name]
    names += [d.template_name for d in config._get_form_displays("edit") if getattr(d, "template_name", None)]
    return names


#: The shared errors block (smallstack/includes/form_errors.html), as inlined.
_SHOWS_ERRORS = "Every edit page that carries a row version shows them through this."


def _offenders(template_names, owner):
    """What's wrong with these edit templates: a self-posting form without the
    version, or one with it that doesn't show the refusal (the shared block)."""
    found = []
    for name in template_names:
        forms = [body for attrs, body in _FORM_RE.findall(_expanded(name)) if _posts_to_itself(attrs)]
        if not forms:
            continue
        if not any(marker in body for body in forms for marker in _CARRIES):
            found.append(f"{owner}: {name} posts without the row version")
        elif not any("row_version_input" in body and _SHOWS_ERRORS in body for body in forms) and not any(
            'name="opened"' in body for body in forms
        ):
            found.append(f"{owner}: {name} doesn't show form errors through smallstack/includes/form_errors.html")
    return found


def test_every_crud_edit_form_carries_the_row_version():
    views = _edit_views()
    assert len(views) > 15, f"only {len(views)} edit views found: the walk is broken"
    offenders = []
    for config in views:
        offenders += _offenders(_edit_templates(config), f"{config.__module__}.{config.__name__}")
    assert not offenders, (
        "These edit forms would quietly undo a change made meanwhile, or not say why a save was refused. "
        'Add {% if row_version %}<input type="hidden" name="{{ row_version_input }}" value="{{ row_version }}">'
        '{% endif %} and {% include "smallstack/includes/form_errors.html" %} inside the form:\n'
        + "\n".join(sorted(set(offenders)))
    )


# -- edit pages that aren't a CRUDView's (G1-1) ------------------------------------------------


def _routed_view_classes():
    from django.urls import URLPattern, URLResolver, get_resolver

    def walk(patterns):
        for p in patterns:
            if isinstance(p, URLResolver):
                yield from walk(p.url_patterns)
            elif isinstance(p, URLPattern):
                view_class = getattr(p.callback, "view_class", None)
                if view_class is not None:
                    yield view_class

    return set(walk(get_resolver().url_patterns))


def test_every_other_update_view_carries_the_row_version():
    """A plain Django UpdateView (runbook, profile) takes RowVersionMixin and
    its template carries the version and shows the refusal."""
    from django.views.generic.edit import BaseUpdateView

    from apps.smallstack.crud import _CRUDUpdateBase

    views = [
        v for v in _routed_view_classes() if issubclass(v, BaseUpdateView) and not issubclass(v, _CRUDUpdateBase)
    ]
    assert len(views) >= 4, views
    offenders = []
    for view in views:
        owner = f"{view.__module__}.{view.__name__}"
        if not issubclass(view, row_versions.RowVersionMixin):
            offenders.append(f"{owner} doesn't take row_versions.RowVersionMixin")
        offenders += _offenders([view.template_name], owner)
    assert not offenders, "\n".join(sorted(offenders))


def _versioned_url_names() -> set[str]:
    """The names of the routes whose view checks a posted row version: every
    CRUD edit view and every RowVersionMixin view."""
    from django.urls import URLPattern, URLResolver, get_resolver

    from apps.smallstack.crud import _CRUDUpdateBase

    names: set[str] = set()

    def walk(patterns, namespace=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, f"{namespace}{p.namespace}:" if p.namespace else namespace)
            elif isinstance(p, URLPattern) and p.name:
                view_class = getattr(p.callback, "view_class", None)
                if view_class and issubclass(view_class, (_CRUDUpdateBase, row_versions.RowVersionMixin)):
                    names.add(f"{namespace}{p.name}")

    walk(get_resolver().url_patterns)
    return names


def test_every_form_posting_to_a_versioned_view_carries_the_version():
    """G4-2: a dialog on another page (the runbook document's Edit Details) posted
    to a versioned view without the version, so the check let it through. Every
    form anywhere whose action is such a route carries it."""
    from apps.smallstack import template_hygiene

    names = _versioned_url_names()
    assert "runbook:document_update" in names and len(names) > 15, sorted(names)
    action = re.compile(r"""action\s*=\s*["']\{%\s*url\s+["']([^"']+)["']""")
    offenders, seen = [], 0
    for path in template_hygiene.project_templates():
        text = path.read_text(errors="replace")
        for attrs, body in _FORM_RE.findall(text):
            target = action.search(attrs)
            if target is None or target.group(1) not in names:
                continue
            seen += 1
            if not any(marker in body for marker in (*_CARRIES, "row_version_input")):
                offenders.append(f"{path.relative_to(template_hygiene.REPO_ROOT)} → {target.group(1)}")
    assert seen >= 2, seen  # the scan sees the runbook dialogs
    assert not offenders, "These forms post to a versioned view without the row version:\n" + "\n".join(offenders)


#: POST forms that show a stored value in an editable field yet carry no
#: version, seen and judged: what they write is not a row an agent edits back.
_PREFILLED_NOT_A_WRITE_BACK = {
    ("tokenmgr/crud/apitoken_detail.html", "rate_limit"): "one field the button names (no agent sets it)",
    ("dashboards/partials/metric_quick.html", "name"): "creates a new metric",
    ("dashboards/partials/goal_add_form.html", "*"): "adds a goal (every field)",
    ("smallstack_dashboards/crud/_dashboard_delete_body.html", "textarea"): "a delete confirmation",
    ("registration/signup.html", "username"): "no row yet",
    ("registration/passwordless_login.html", "email"): "no row",
    ("smallstack_blog/crud/issue_detail.html", "to"): "sends a test email",
    ("blog/public/subscribe.html", "email"): "a subscription request",
    ("runbook/runbook_make_template_confirm.html", "name"): "creates a new runbook",
    ("runbook/runbook_detail.html", "name"): "make-template: creates a new runbook",
    ("access/review_detail.html", "note"): "a decision's note, not the row's value",
    ("access/partials/group_create_form.html", "name"): "creates a group",
}

_INPUT_RE = re.compile(r"<input\b([^>]*)>", re.S | re.I)
_TEXTAREA_RE = re.compile(r"<textarea\b[^>]*>(.*?)</textarea>", re.S | re.I)


def _prefilled_fields(body: str) -> list[str]:
    """The editable fields of a form body that show a value from the page's
    context (``value="{{ x.y }}"``, ``<textarea>{{ x }}</textarea>``)."""
    found = []
    for attrs in _INPUT_RE.findall(body):
        kind = re.search(r'type\s*=\s*"([^"]+)"', attrs)
        if kind and kind.group(1).lower() in ("hidden", "checkbox", "radio", "submit", "button", "file"):
            continue
        if re.search(r'value\s*=\s*"[^"]*\{\{', attrs):
            name = re.search(r'name\s*=\s*"([^"]+)"', attrs)
            found.append(name.group(1) if name else "input")
    found += ["textarea" for content in _TEXTAREA_RE.findall(body) if "{{" in content]
    return found


def test_every_form_writing_back_a_shown_value_carries_a_version():
    """C2-25: the gap G3-1 and G4-2 went through. A POST form that shows a stored
    value in a field the person can change, and posts it back, is an edit form
    whether or not a Django form is bound (the runbook content editor, the
    Access group page's rename box, a metric value correction): it carries a
    version (row_version_input, the dashboards' opened, or the runbook editor's
    content version), or is judged above."""
    from apps.smallstack import template_hygiene

    markers = (*_CARRIES, "row_version", "content_version")
    offenders, judged_seen = [], set()
    for path in template_hygiene.project_templates():
        name = "/".join(path.parts[path.parts.index("templates") + 1 :]) if "templates" in path.parts else path.name
        for attrs, body in _FORM_RE.findall(path.read_text(errors="replace")):
            if not re.search(r"""method\s*=\s*["']?post""", attrs, re.I):
                continue
            fields = _prefilled_fields(body)
            if not fields or any(marker in body for marker in markers):
                continue
            if (name, "*") in _PREFILLED_NOT_A_WRITE_BACK:
                judged_seen.add((name, "*"))
                continue
            for field in fields:
                if (name, field) in _PREFILLED_NOT_A_WRITE_BACK:
                    judged_seen.add((name, field))
                else:
                    offenders.append(f"{name}: {field}")
    assert not offenders, (
        "These forms post back a value they showed without a version, so a save can undo an "
        "agent's change made meanwhile. Add {% row_version_input obj %} and check it with "
        "row_versions.refuse_if_stale / refuse_post_if_stale, or judge them in "
        "_PREFILLED_NOT_A_WRITE_BACK:\n" + "\n".join(sorted(set(offenders)))
    )
    assert judged_seen == set(_PREFILLED_NOT_A_WRITE_BACK), set(_PREFILLED_NOT_A_WRITE_BACK) - judged_seen


#: Edit paths outside CRUD and UpdateView, seen and judged: no agent edits these
#: rows (no REST or MCP write), or the form merges what it opened on.
_NOT_AGENT_EDITABLE = {
    ("apps/heartbeat/views.py", "maintenance_edit"): "MaintenanceWindow has no REST or MCP write",
    ("apps/api/admin_views.py", "APIAdminLimitsView"): "the site's one RateLimitPolicy row; no REST or MCP write",
    ("apps/dashboards/views.py", "DashboardCardEditView"): "ComponentForm merges what the dialog opened on (opened)",
}


def test_every_page_saving_a_form_over_an_existing_row_checks_the_version():
    """A view that binds a POST to a form over an existing row (``Form(request.POST,
    ..., instance=x)``) outside the CRUD engine is an edit page: it calls
    row_versions.refuse_if_stale (or is judged above). The blog Studio editor
    and settings page saved over an agent's MCP edit before (G1-1)."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    found, offenders = set(), []
    for path in (root / "apps").rglob("*.py"):
        if "tests" in path.parts or "migrations" in path.parts:
            continue
        text = path.read_text()
        if "request.POST" not in text:
            continue
        for node in ast.parse(text).body:  # a module-level function or class is the unit judged
            if not isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                continue
            source = ast.get_source_segment(text, node) or ""
            if not re.search(r"request\.POST[^)]*instance=|instance=[^)]*request\.POST", source, re.S):
                continue
            key = (str(path.relative_to(root)), node.name)
            found.add(key)
            if key not in _NOT_AGENT_EDITABLE and "refuse_if_stale" not in source:
                offenders.append(f"{key[0]}: {key[1]}")
    assert ("apps/blog/studio_views.py", "_editor") in found, sorted(found)  # the scan sees them
    assert not offenders, (
        "These save a form over an existing row without checking its version; an agent's edit made "
        "while the page was open is lost. Call row_versions.refuse_if_stale(form, request, obj) inside "
        "the save's transaction.atomic() and put {% row_version_input obj %} in the form:\n" + "\n".join(offenders)
    )
    assert set(_NOT_AGENT_EDITABLE) <= found, set(_NOT_AGENT_EDITABLE) - found  # no stale entries


class _FormFields(HTMLParser):
    """The fields the page's own edit form would post, as a browser sends them."""

    def __init__(self):
        super().__init__()
        self.forms, self._form, self._select, self._textarea = [], None, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self._form = {"attrs": a, "fields": []}
            self.forms.append(self._form)
        if self._form is None:
            return
        kind = a.get("type", "text")
        if tag == "input" and a.get("name") and kind not in ("submit", "button", "file"):
            if kind not in ("checkbox", "radio") or "checked" in a:
                self._form["fields"].append([a["name"], a.get("value", "on" if kind == "checkbox" else "")])
        elif tag == "textarea" and a.get("name"):
            self._textarea = [a["name"], ""]
            self._form["fields"].append(self._textarea)
        elif tag == "select" and a.get("name"):
            self._select = a["name"]
        elif tag == "option" and self._select and "selected" in a:
            self._form["fields"].append([self._select, a.get("value", "")])

    def handle_data(self, data):
        if self._textarea is not None:
            self._textarea[1] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._textarea = None
        elif tag == "select":
            self._select = None
        elif tag == "form":
            self._form = None


def _the_edit_form(html: str) -> dict[str, list[str]]:
    parser = _FormFields()
    parser.feed(html)
    form = next(f for f in parser.forms if any(n == "_row_version" for n, _ in f["fields"]))
    data: dict[str, list[str]] = {}
    for name, value in form["fields"]:
        data.setdefault(name, []).append(value)
    return data


def _playlist(admin):
    from apps.dashboards.models import Playlist

    return Playlist.objects.create(name="rv list", slug="rv-list", created_by=admin)


def _metric(admin):
    from apps.dashboards.models import Metric

    return Metric.objects.create(name="rv metric", key="rv_metric", dataset="smallstack_requests", created_by=admin)


def _job(admin):
    from apps.scheduler.models import ScheduledJob

    return ScheduledJob.objects.create(
        name="rv job", task_path="apps.tasks.tasks.noop", schedule_type="interval", interval_spec="1d"
    )


@pytest.mark.parametrize(
    "make, url_name, mine, theirs",
    [
        (
            lambda admin: User.objects.create_user("rv-person", password="pw-123456"),
            "manage/users-update",
            ("last_name", "Mine"),
            ("first_name", "Agent"),
        ),
        (_playlist, "dashboards/playlists-update", ("name", "Mine"), ("description", "Agent")),
        (_metric, "dashboards/metrics-update", ("name", "Mine"), ("description", "Agent")),
        (_job, "scheduler/jobs-update", ("interval_spec", "2d"), ("description", "Agent")),
    ],
    ids=["user", "playlist", "metric", "scheduled-job"],
)
def test_a_custom_edit_form_does_not_undo_an_agents_edit(client, make, url_name, mine, theirs):
    """T3-1: the page is opened, an agent saves a field, then the person saves the
    page as loaded with another field changed. The agent's edit stays."""
    admin = User.objects.create_superuser("rv-admin", "rv-admin@example.com", "pw-123456")
    client.force_login(admin)
    obj = make(admin)
    url = reverse(url_name, kwargs={"pk": obj.pk})
    data = _the_edit_form(client.get(url).content.decode())
    type(obj)._base_manager.filter(pk=obj.pk).update(**{theirs[0]: theirs[1]})  # the agent, meanwhile
    data[mine[0]] = [mine[1]]
    resp = client.post(url, data)
    assert resp.status_code == 200, resp.get("Location")
    html = resp.content.decode()
    assert "Someone saved this since you opened it" in html, resp.context["form"].errors
    assert 'class="stale-version-reload"' in html and 'role="alert"' in html  # one shared message (G2-2)
    page_title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
    assert mine[1] not in page_title and mine[1] not in html.split("<form", 1)[0]  # the header as stored (G2-3)
    obj.refresh_from_db()
    assert getattr(obj, theirs[0]) == theirs[1]
    assert getattr(obj, mine[0]) != mine[1]
