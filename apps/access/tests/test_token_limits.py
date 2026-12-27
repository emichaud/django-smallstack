"""Which groups each API token is limited to, in the review, the evidence pack
and the findings."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from apps.access import evidence, reviews
from apps.access.checks import unlimited_staff_tokens
from apps.access.models import AccessReview
from apps.smallstack.models import APIToken

pytestmark = pytest.mark.django_db
User = get_user_model()
START, END = date(2026, 7, 1), date(2026, 9, 30)


@pytest.fixture
def group(manager):
    g = Group.objects.create(name="Token job")
    manager.groups.add(g)
    return g


@pytest.fixture
def tokens(manager, group):
    APIToken.create_token(user=manager, name="agent", groups=[group])
    APIToken.create_token(user=manager, name="laptop")
    return manager


def test_the_review_freezes_what_each_token_is_held_to(tokens, group, root):
    review = reviews.open_review(period_start=START, period_end=END, scope="privileged", actor=root)
    group.delete()
    APIToken.objects.all().delete()
    facts = review.items.get(user_label="manager").facts
    assert facts["live_tokens"] == 2 and facts["unlimited_tokens"] == 1
    assert [(t["name"], t["limited"], t["groups"]) for t in facts["tokens"]] == [
        ("laptop", False, []),
        ("agent", True, ["Token job"]),
    ]
    row = next(r for r in reviews.review_csv_rows(review) if r["username"] == "manager")
    assert row["unlimited_tokens"] == 1
    assert row["token_groups"] == "laptop: not limited; agent: Token job"
    assert set(row) == set(reviews.REVIEW_CSV_COLUMNS)


def test_a_limited_token_with_no_groups_left_is_not_called_unlimited(tokens, group):
    group.delete()
    agent = next(t for t in reviews.token_facts(tokens) if t["name"] == "agent")
    assert agent["limited"] and agent["groups"] == []
    assert "agent: no groups left" in reviews._token_groups_text(reviews.token_facts(tokens))


def test_a_review_opened_before_says_not_recorded(tokens, root, client):
    """Its frozen facts have only the count: blank, never "0 unlimited"."""
    review = reviews.open_review(period_start=START, period_end=END, scope="privileged", actor=root)
    for item in review.items.all():
        facts = {k: v for k, v in item.facts.items() if k not in ("tokens", "unlimited_tokens")}
        type(item).objects.filter(pk=item.pk).update(facts=facts)
    row = next(r for r in reviews.review_csv_rows(review) if r["username"] == "manager")
    assert (row["live_tokens"], row["unlimited_tokens"], row["token_groups"]) == (2, "", "")
    client.force_login(root)
    page = client.get(reverse("access:review_detail", kwargs={"pk": review.pk})).content.decode()
    assert "2 live tokens" in page and "not limited to groups" not in page


def test_the_pages_name_the_groups(tokens, root, client):
    review = reviews.open_review(period_start=START, period_end=END, scope="privileged", actor=root)
    client.force_login(root)
    detail = client.get(reverse("access:review_detail", kwargs={"pk": review.pk})).content.decode()
    assert "1 not limited to groups" in detail and "agent (staff): Token job" in detail
    printed = client.get(reverse("access:review_print", kwargs={"pk": review.pk})).content.decode()
    assert "agent: Token job" in printed and "laptop: not limited" in printed
    account = client.get(reverse("access:user_detail", kwargs={"pk": tokens.pk})).content.decode()
    assert "only Token job" in account and "not limited to groups" in account


def test_the_credentials_sheet_names_the_groups(tokens, root):
    APIToken.create_token(user=tokens, name="old")[0].revoke()
    sheet = evidence.build(START, END, scope="privileged", generated_by=root).sheet("credentials")
    by = {r["name"]: r for r in sheet.rows}
    assert by["agent"]["group_limited"] is True and by["agent"]["groups"] == "Token job"
    assert by["laptop"]["group_limited"] is False and by["laptop"]["groups"] == ""
    assert sheet.summary["active_not_limited_to_groups"] == 1  # not the revoked one


def test_the_credentials_sheet_reads_groups_once(tokens, group, django_assert_num_queries):
    for n in range(5):
        APIToken.create_token(user=tokens, name=f"more {n}", groups=[group])
    with django_assert_num_queries(2):
        evidence.credentials_sheet(*reviews._period_bounds(START, END), AccessReview.Scope.PRIVILEGED)


def test_the_finding_lists_live_unlimited_staff_tokens(tokens, root, alice):
    past = timezone.now() - timedelta(days=1)
    APIToken.create_token(user=root, name="root ci")
    # None of these: read-only, expired, revoked, auth-level (its own finding), a sign-in, an owner who isn't staff.
    APIToken.create_token(user=tokens, name="reader", access_level="readonly")
    APIToken.create_token(user=tokens, name="expired", expires_at=past)
    APIToken.create_token(user=tokens, name="revoked")[0].revoke()
    APIToken.create_token(user=root, name="auth", access_level="auth")
    APIToken.create_token(user=tokens, name="Login token", token_type="login", access_level="")
    APIToken.create_token(user=alice, name="alice")
    finding = unlimited_staff_tokens()
    assert [r["label"] for r in finding.rows] == ["root ci", "laptop"]  # superusers first
    assert finding.count == 2 and finding.severity == "info"
    assert "1 belongs to a superuser" in finding.summary


def test_the_finding_clears_when_every_staff_token_is_limited(tokens):
    APIToken.objects.get(name="laptop").revoke()
    finding = unlimited_staff_tokens()
    assert (finding.count, finding.severity) == (0, "ok")
