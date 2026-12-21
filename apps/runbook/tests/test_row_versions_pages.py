"""G1-1: a plain Django UpdateView edit page (RowVersionMixin) doesn't undo a
change made while it was open: the runbook document's details page, where an
agent's runbook_put_document can retitle the document meanwhile."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.runbook import service
from apps.runbook.tests._factory import make_document, make_runbook
from apps.smallstack.tests.test_row_versions import _the_edit_form

pytestmark = pytest.mark.django_db


def test_the_document_details_page_doesnt_undo_an_agents_edit(client):
    admin = get_user_model().objects.create_superuser("rv-rb", "rv-rb@example.com", "pw-123456")
    client.force_login(admin)
    runbook = make_runbook(name="Ops", owner=admin)
    doc = make_document(title="Restart", runbook=runbook, key="restart", created_by=admin)
    url = reverse("runbook:document_update", kwargs={"pk": doc.pk})
    data = _the_edit_form(client.get(url).content.decode())
    service.put_document("ops", "restart", body="# Restart\n\nAgent's steps.", title="Restart (agent)", actor=admin)
    data["description"] = ["Mine"]
    resp = client.post(url, data)
    html = resp.content.decode()
    assert resp.status_code == 200, resp.get("Location")
    assert "Someone saved this since you opened it" in html and 'role="alert"' in html
    doc.refresh_from_db()
    assert (doc.title, doc.description) == ("Restart (agent)", "")


def _dialog_form(html: str, action: str) -> dict[str, list[str]]:
    """The fields the page's dialog would post to ``action``."""
    from apps.smallstack.tests.test_row_versions import _FormFields

    parser = _FormFields()
    parser.feed(html)
    form = next(f for f in parser.forms if f["attrs"].get("action") == action)
    data: dict[str, list[str]] = {}
    for name, value in form["fields"]:
        data.setdefault(name, []).append(value)
    return data


def test_the_document_pages_edit_details_dialog_doesnt_undo_an_agents_rename(client):
    """G4-2: the dialog on the document page posts to the details view, and posted
    no version, so the check let it through."""
    from apps.smallstack.tests.agent_client import Agent

    admin = get_user_model().objects.create_superuser("g42-admin", "g42@example.com", "pw-123456")
    client.force_login(admin)
    runbook = make_runbook(name="Ops", owner=admin)
    doc = make_document(title="Restart", runbook=runbook, key="restart", created_by=admin)
    action = reverse("runbook:document_update", kwargs={"pk": doc.pk})
    data = _dialog_form(client.get(doc.get_absolute_url()).content.decode(), action)
    assert "_row_version" in data
    Agent(admin).tool(
        "runbook_put_document", {"runbook": "ops", "key": "restart", "body": "# R", "title": "Agent title"}
    )
    data["title"] = ["Typed in the dialog"]
    resp = client.post(action, data)
    assert resp.status_code == 200 and "Someone saved this since you opened it" in resp.content.decode()
    doc.refresh_from_db()
    assert doc.title == "Agent title"


def test_the_runbook_pages_dialog_doesnt_undo_an_agents_publish(client):
    """The runbook's own dialog (name, description, icon, published): an agent
    publishes it over REST while the page is open; the person's rename from the
    dialog as loaded would have unpublished it."""
    from apps.smallstack.tests.agent_client import Agent

    admin = get_user_model().objects.create_superuser("g42-rb", "g42rb@example.com", "pw-123456")
    client.force_login(admin)
    runbook = make_runbook(name="Ops", owner=admin)
    action = reverse("runbook:runbook_update", kwargs={"slug": runbook.slug})
    data = _dialog_form(
        client.get(reverse("runbook:runbook_detail", kwargs={"slug": runbook.slug})).content.decode(), action
    )
    assert "_row_version" in data
    resp = Agent(admin).rest("POST", reverse("runbook:api_runbook_publish", kwargs={"slug": runbook.slug}))
    assert resp.status_code == 200, resp.content
    runbook.refresh_from_db()
    assert runbook.is_public
    data["name"] = ["Operations"]
    resp = client.post(action, data)
    assert resp.status_code == 200 and "Someone saved this since you opened it" in resp.content.decode()
    runbook.refresh_from_db()
    assert runbook.is_public and runbook.name == "Ops"
