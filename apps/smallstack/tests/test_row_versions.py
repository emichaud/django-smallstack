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
from datetime import date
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
    assert row_versions.parse_if_match("") is None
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
