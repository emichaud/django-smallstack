"""A directory display name is made fit to show before it's stored
(evaluation 56 round 2, H3-4): a UTF-8 name a proxy sends in a plain header is
read as UTF-8, not latin-1 mojibake with a C1 control in it, and control and
invisible format characters are dropped and the length capped on every path
into :func:`resolve_identity` (the headers reader, Easy Auth, a caller)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.access import directory, registry
from apps.access.models import DirectoryIdentity
from apps.access.providers.headers import utf8_header_text
from apps.access.registry import register_group, sync_groups
from apps.smallstack.logging import clean_display_text

pytestmark = pytest.mark.django_db

User = get_user_model()


def as_wsgi(text: str) -> str:
    """A header value as a WSGI server hands it to Django: its UTF-8 bytes
    read as latin-1 (PEP 3333)."""
    return text.encode("utf-8").decode("latin-1")


@pytest.fixture
def headers_proxy(settings, monkeypatch):
    monkeypatch.setattr(registry, "_groups", {})
    monkeypatch.setattr(registry, "_role_overlays", {})
    register_group("Ops team", permissions=["auth.view_group"], app_label="tests", directory_role="Ops.Team")
    sync_groups(source="test")
    settings.SMALLSTACK_DIRECTORY_PROXY_TRUSTED = True
    settings.SMALLSTACK_DIRECTORY_PRINCIPAL_READER = "apps.access.providers.headers.read_principal"
    settings.SMALLSTACK_DIRECTORY_HEADER_NAME = "X-Forwarded-Preferred-Username"
    auth = "django.contrib.auth.middleware.AuthenticationMiddleware"
    at = settings.MIDDLEWARE.index(auth) + 1
    settings.MIDDLEWARE = [
        *settings.MIDDLEWARE[:at],
        "apps.access.providers.proxy.TrustedProxyMiddleware",
        *settings.MIDDLEWARE[at:],
    ]


def _sign_in(client, name: str, subject: str = "sub-h3"):
    return client.get(
        "/profile/",
        HTTP_X_FORWARDED_USER=subject,
        HTTP_X_FORWARDED_GROUPS="Ops.Team",
        HTTP_X_FORWARDED_EMAIL=f"{subject}@example.com",
        HTTP_X_FORWARDED_PREFERRED_USERNAME=as_wsgi(name),
    )


def test_a_utf8_name_in_a_plain_header_is_stored_as_sent(client, headers_proxy):
    """The H3 repro, through the real middleware stack and the headers reader."""
    page = _sign_in(client, "Sam <b>Ops</b> Ünï")
    assert page.status_code == 200
    identity = DirectoryIdentity.objects.get(subject="sub-h3")
    assert identity.display_name == "Sam <b>Ops</b> Ünï"  # read back
    assert identity.user.profile.display_name == "Sam <b>Ops</b> Ünï"
    assert (identity.user.first_name, identity.user.last_name) == ("Sam", "<b>Ops</b> Ünï")
    assert "Sam &lt;b&gt;Ops&lt;/b&gt; Ünï" in page.content.decode()


def test_control_and_format_characters_are_dropped_from_a_header_name(client, headers_proxy):
    _sign_in(client, "Sam‮​ Ops\x1b[31m\u0085\U000e0041 Ünï", subject="sub-ctl")
    identity = DirectoryIdentity.objects.get(subject="sub-ctl")
    assert identity.display_name == "Sam Ops[31m Ünï"
    assert identity.user.profile.display_name == "Sam Ops[31m Ünï"


def test_a_name_that_isnt_utf8_is_kept_as_latin1():
    assert utf8_header_text("Ren\xe9") == "René"  # one latin-1 byte, not UTF-8: as it is
    assert utf8_header_text(as_wsgi("Zoë")) == "Zoë"
    assert utf8_header_text("plain") == "plain"


@pytest.mark.parametrize(
    "name, stored",
    [
        ("Sam‮Ops", "SamOps"),  # a bidi override (an Easy Auth claim could carry one)
        ("Sam Ops", "SamOps"),
        ("Sam\nOps", "Sam Ops"),
        ("﻿Sam", "Sam"),
        ("Zoë 👩‍💻", "Zoë 👩‍💻"),  # the joiner in an emoji sequence is kept
        ("می‌خواهم", "می‌خواهم"),  # and the non-joiner Persian needs
        ("  a   b  ", "a b"),
        ("\x00​", ""),
    ],
)
def test_resolve_identity_cleans_the_name_on_every_path(name, stored):
    identity = directory.resolve_identity("entra", f"s-{abs(hash(name))}", email="", name=name)
    identity.refresh_from_db()
    assert identity.display_name == stored
    identity.user.profile.refresh_from_db()
    assert identity.user.profile.display_name == stored[:100]


def test_a_long_name_is_capped():
    identity = directory.resolve_identity("entra", "s-long", name="n" * 500)
    identity.refresh_from_db()
    assert identity.display_name == "n" * 150
    assert clean_display_text("n" * 500, 10) == "n" * 10


# --- H4-1, H4-3 (evaluation 56 round 2) -------------------------------------------


@pytest.mark.parametrize("ch", ["\u3164", "\u115f", "\u1160", "\uffa0", "\u2800", "\u034f", "\u180e"])
def test_an_invisible_character_that_isnt_cf_is_dropped_from_a_name(ch):
    """H4-1: these draw nothing but aren't Unicode format characters, so a
    category check let them through."""
    assert clean_display_text(f"Sam{ch} Ops", 150) == "Sam Ops"


def test_an_emoji_keeps_its_variation_selector():
    assert clean_display_text("Sam \u2764\ufe0f", 150) == "Sam \u2764\ufe0f"


@pytest.mark.parametrize(
    "email",
    [
        "evil\u202egro.elpmaxe@example.com",  # a right-to-left override: reads as another address
        "sam\u200b@example.com",
        "sam\x07@example.com",
        "not an email",
    ],
)
def test_a_directory_email_that_isnt_one_is_not_stored(client, headers_proxy, email):
    """H4-3: the email header was stored as sent on the account and the
    identity, control characters and all. Through the real middleware and the
    headers reader (which hands the header over as WSGI's latin-1)."""
    page = client.get(
        "/profile/",
        HTTP_X_FORWARDED_USER="sub-mail",
        HTTP_X_FORWARDED_GROUPS="Ops.Team",
        HTTP_X_FORWARDED_EMAIL=as_wsgi(email),
        HTTP_X_FORWARDED_PREFERRED_USERNAME="Sam",
    )
    assert page.status_code == 200  # the sign-in goes on
    identity = DirectoryIdentity.objects.get(subject="sub-mail")
    assert identity.email == ""
    assert not identity.user.email  # read back: nothing stored on the account


def test_a_good_directory_email_is_still_stored(client, headers_proxy):
    client.get(
        "/profile/",
        HTTP_X_FORWARDED_USER="sub-ok",
        HTTP_X_FORWARDED_GROUPS="Ops.Team",
        HTTP_X_FORWARDED_EMAIL="Sam.Ops@Example.com",
    )
    identity = DirectoryIdentity.objects.get(subject="sub-ok")
    assert identity.email == "Sam.Ops@Example.com"
    assert identity.user.email == "sam.ops@example.com"
