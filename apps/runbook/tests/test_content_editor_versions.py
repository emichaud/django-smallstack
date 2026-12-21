"""G3-1 / G4-3 / G3-2: the runbook content editor and an agent writing the same
document. The agent writes over /mcp while the page is open; the page then posts
what it rendered. Nothing either side wrote is lost: the page's save is refused
(typed text kept), and a person's save is a new version, so an agent holding
the old version number is refused too."""

from __future__ import annotations

import re

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.runbook.models import Document
from apps.runbook.tests._factory import make_document, make_runbook
from apps.smallstack.tests.agent_client import Agent

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def setup(client):
    admin = get_user_model().objects.create_superuser("g31-admin", "g31@example.com", "pw-123456")
    client.force_login(admin)
    runbook = make_runbook(name="Ops", owner=admin)
    doc = make_document(title="Log", runbook=runbook, key="log", body="line one\n", created_by=admin)
    return admin, doc, reverse("runbook:document_edit_content", kwargs={"pk": doc.pk})


def _opened(client, url):
    html = client.get(url).content.decode()
    version = re.search(r'name="_content_version" value="([^"]+)"', html).group(1)
    content = re.search(r"<textarea[^>]*>(.*?)</textarea>", html, re.S).group(1)
    return version, content


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("runbook_append_document", {"runbook": "ops", "key": "log", "body": "AGENT appended line"}),
        (
            "runbook_put_document",
            {"runbook": "ops", "key": "log", "body": "Agent v2 IMPORTANT", "on_exists": "overwrite"},
        ),
        ("runbook_put_document", {"runbook": "ops", "key": "log", "body": "Agent v2 IMPORTANT"}),
    ],
    ids=["append", "put-overwrite", "put-new-version"],
)
def test_the_editor_doesnt_overwrite_an_agents_write(client, setup, tool, arguments):
    admin, doc, url = setup
    version, content = _opened(client, url)
    Agent(admin).tool(tool, arguments)
    agent_head = Document.objects.get(pk=doc.pk).content_text
    resp = client.post(url, {"content": content + "human line\n", "_content_version": version})
    html = resp.content.decode()
    assert resp.status_code == 200
    assert "Someone saved this since you opened it" in html and 'role="alert"' in html
    assert "human line" in html  # what was typed is still on the page
    assert Document.objects.get(pk=doc.pk).content_text == agent_head  # the agent's text stands


def test_a_persons_save_is_a_version_an_agents_stale_put_cant_replace(client, setup):
    admin, doc, url = setup
    agent = Agent(admin)
    read = agent.tool("runbook_get_document", {"runbook": "ops", "key": "log"})
    version, content = _opened(client, url)
    assert client.post(url, {"content": "person's text\n", "_content_version": version}).status_code == 302
    refusal = agent.tool_refusal(
        "runbook_put_document",
        {
            "runbook": "ops",
            "key": "log",
            "body": "agent",
            "on_exists": "overwrite",
            "expected_version": read["version"],
        },
    )
    assert refusal["code"] == "conflict"
    doc.refresh_from_db()
    assert doc.version == 2 and "person's text" in doc.content_text
    assert "line one" in doc.versions.get(version=1).content_text  # history keeps what the save replaced
