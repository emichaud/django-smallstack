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
