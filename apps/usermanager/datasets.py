"""Bundled dataset for user management: the user directory (no credentials)."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db.models import Model, QuerySet

from apps.calendar import register_calendar
from apps.datasets.framework import framework_dataset


@framework_dataset(
    "smallstack_users",
    label="Users",
    description=(
        "The user directory: identity, staff/superuser flags, activity state, join and last-login dates. "
        "No credential fields."
    ),
    columns=[
        "username",
        "email",
        "first_name",
        "last_name",
        "is_staff",
        "is_superuser",
        "is_active",
        "date_joined",
        "last_login",
    ],
    # Free text (evaluation 55 T3-9): a "contains…" box and is-empty, never probed for choices.
    filterable=[
        "username",
        "email",
        "is_staff",
        "is_superuser",
        "is_active",
        "date_joined",
        "last_login",
        "first_name",
        "last_name",
    ],
    free_text=["first_name", "last_name"],
)
def users() -> QuerySet[Model]:
    return get_user_model()._default_manager.all()


# ---------------------------------------------------------------------------
# Calendar protocol
# ---------------------------------------------------------------------------

register_calendar(
    "smallstack_users",
    start="date_joined",
    title="username",
    subtitle="email",
    label="User sign-ups",
    description="Each account on the day it joined.",
)
