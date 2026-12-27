"""The OAuth consent page's choice: everything, or only what some groups allow.

Kept apart from the token manager's mint form, which a project may not install."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django import forms
from django.contrib.auth.models import Group
from django.db.models import QuerySet

from apps.smallstack.token_groups import AllowedModel, TokenLimitedUserMixin, describe, groups_refusal

REACH_ALL = "all"
REACH_GROUPS = "groups"


def consent_groups(user: Any) -> QuerySet[Group]:
    """The groups ``user`` may limit a connection to: their own, or any for a
    superuser. None when the project's User model can't carry a limit
    (such a token would be refused everywhere)."""
    if not isinstance(user, TokenLimitedUserMixin):
        return Group.objects.none()
    groups = Group.objects.all() if user.is_superuser else Group.objects.filter(user__pk=user.pk)
    return groups.order_by("name")


@dataclass(frozen=True)
class GroupChoice:
    """One checkbox on the page, with what ticking it allows."""

    group: Group
    checked: bool
    allowed: list[AllowedModel]


class ConsentForm(forms.Form):
    """Read from the consent POST. One without ``reach`` (a script written
    before it existed) means everything; one that names groups without choosing
    the limit is refused, never widened."""

    reach = forms.ChoiceField(choices=[(REACH_ALL, "all"), (REACH_GROUPS, "groups")], required=False)
    groups = forms.ModelMultipleChoiceField(queryset=Group.objects.none(), required=False)

    def __init__(self, *args: Any, owner: Any, access_level: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.owner = owner
        self.access_level = access_level
        self.offered = consent_groups(owner)
        self.fields["groups"].queryset = self.offered  # type: ignore[attr-defined]

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        if self.errors:
            return cleaned
        groups = list(cleaned["groups"])
        if cleaned["reach"] == REACH_GROUPS:
            refusal = groups_refusal(self.owner, groups, self.access_level)
            if refusal:
                self.add_error("groups", refusal)
        elif groups:
            self.add_error("reach", "Choose “Only what these groups allow” to use the groups.")
        return cleaned

    def chosen_groups(self) -> list[Group] | None:
        """For ``APIToken.create_token(groups=)``: ``None`` when not limited."""
        if self.cleaned_data["reach"] != REACH_GROUPS:
            return None
        return list(self.cleaned_data["groups"])

    # --- for the template -------------------------------------------------------

    @property
    def limiting(self) -> bool:
        return self["reach"].value() == REACH_GROUPS

    @property
    def problem(self) -> str:
        return next((str(errors[0]) for errors in self.errors.values()), "") if self.is_bound else ""

    def choices(self) -> list[GroupChoice]:
        ticked = {str(value) for value in self["groups"].value() or []}
        return [
            GroupChoice(group, str(group.pk) in ticked, describe(self.owner, [group], self.access_level))
            for group in self.offered
        ]
