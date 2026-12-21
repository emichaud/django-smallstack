"""G5-1: a partial update (REST PATCH, MCP ``update_*``, ``sc set``) changes what
it sends and nothing else. ``merge_form_payload`` seeds the row's stored values
for the view's fields; a form field it can't seed (form-only, or a many-to-many
or model field the view doesn't list) arrives absent, and for some forms absent
means "clear" (a post's ``tag_names`` cleared every tag). Every such field on a
form an agent can update is either named in the form's ``kept_when_absent`` or
judged here with why its absence changes nothing."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.django_db

#: (model, field): why leaving it out of a partial update changes nothing.
_ABSENT_CHANGES_NOTHING = {
    ("MonitoredEndpoint", "mode"): "absent reads as 'custom' for an existing row, what it is",
    ("WebhookEndpoint", "secret"): "write-only: blank keeps the stored secret",
    ("WebhookReceiver", "secret"): "write-only: blank keeps the stored secret",
    **{
        (model, field): "the owned form reads absent as 'no change' (clean)"
        for model in ("Metric", "Dashboard", "Report", "Playlist", "GoalList", "Component")
        for field in ("visibility", "archived")
    },
    ("Dashboard", "version"): "a check, not a value: absent means no check",
}


def _agent_updatable():
    from django.urls import get_resolver

    from apps.smallstack.crud import CRUDView

    get_resolver().url_patterns  # every CRUDView registered
    for model, config in CRUDView._registry.items():
        if getattr(config, "enable_api", False) or getattr(config, "enable_mcp", False):
            yield model, config


def test_every_unseeded_form_field_is_kept_or_judged():
    offenders, judged = [], set()
    for model, config in _agent_updatable():
        form_class = config.form_class or config._make_form_class()
        seeded = set(config.fields or config._get_detail_fields() or [])
        stored = {f.name for f in model._meta.concrete_fields} | {f.name for f in model._meta.many_to_many}
        kept = set(getattr(form_class, "kept_when_absent", ()))
        for name in form_class.base_fields:
            if name in seeded and name in stored:
                continue  # merge_form_payload seeds it from the row
            key = (model.__name__, name)
            if name in kept:
                continue
            if key in _ABSENT_CHANGES_NOTHING:
                judged.add(key)
            else:
                offenders.append(f"{model.__name__}.{name} ({form_class.__name__})")
    assert not offenders, (
        "A partial update leaves these form fields out, and nothing says that keeps the row as it is. "
        "Name them in the form's kept_when_absent (filled from the form's initial for the row), or judge "
        "them here:\n" + "\n".join(sorted(offenders))
    )
    assert judged == set(_ABSENT_CHANGES_NOTHING), set(_ABSENT_CHANGES_NOTHING) - judged


def test_patching_one_field_leaves_a_posts_form_only_fields_as_stored():
    """The behaviour behind the rule, through merge_form_payload and the form
    every partial update path builds."""
    from django.contrib.auth import get_user_model

    from apps.blog import service
    from apps.blog.forms import PostForm
    from apps.blog.models import Blog
    from apps.blog.views import PostCRUDView
    from apps.smallstack.form_bridge import build_form, merge_form_payload

    owner = get_user_model().objects.create_user("g51-owner", password="pw")
    blog = Blog.objects.create(name="B", slug="b", owner=owner)
    post = service.create_post(blog, title="T", body_markdown="x", tags=["alpha", "beta"], actor=owner)
    data = merge_form_payload(
        PostForm,
        {"excerpt": "only"},
        instance=post,
        instance_fields=PostCRUDView.fields or PostCRUDView._get_detail_fields(),
    )
    form = build_form(PostForm, data, instance=post, user=owner)
    assert form.is_valid(), form.errors
    assert sorted(form.cleaned_data["tag_names"]) == ["alpha", "beta"]
