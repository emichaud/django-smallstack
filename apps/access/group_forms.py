"""The group form Django admin and Explorer share (G9-8): the Access pages'
rules on a ModelForm over ``auth.Group``, given the ``user`` filling it in.

- **Permissions:** the list offers what ``user`` holds (and what the group
  already grants, so it can be read); adding or removing one ``user`` doesn't
  hold is refused, as on the Access pages (a superuser holds all).
- **Read bar:** ``user`` must read access (``accounts.view_user``), as on
  the Access pages, REST and the CLI.
- **Name:** :func:`apps.access.services.group_name_refusal` (unique ignoring
  case, at most 150 characters, not only digits); a group declared in code
  keeps its name (the sync would make it again).

Without a ``user`` it fails closed: nothing changes."""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib.auth.models import Group, Permission

from . import services


class GroupRulesForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = ["name", "permissions"]

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._rules_user = user
        field = self.fields.get("permissions")
        if field is not None and not (user is not None and user.is_active and user.is_superuser):
            held = user.get_all_permissions() if user is not None and user.is_active else set()
            pks = [p.pk for p in Permission.objects.select_related("content_type") if services.perm_name(p) in held]
            if self.instance.pk:
                pks += list(self.instance.permissions.values_list("pk", flat=True))
            field.queryset = field.queryset.filter(pk__in=pks)  # type: ignore[attr-defined]
        if self.instance.pk and services.declared_in_code(self.instance):
            name = self.fields["name"]
            name.disabled = True
            name.help_text = "Declared in code (groups.py): the sync would make it again under its declared name."

    def clean_name(self) -> str:
        name = services.normalize_group_name(self.cleaned_data.get("name") or "")
        if self.instance.pk and name == self.instance.name:
            return name
        refusal = services.group_name_refusal(name, group=self.instance if self.instance.pk else None)
        if refusal:
            raise forms.ValidationError(refusal)
        return name

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        user = self._rules_user
        if user is None:
            raise forms.ValidationError("Changing a group needs to know who is asking.")
        if not services.can_read_access(user):
            # The read bar every surface asks of a group write (G1-4).
            raise forms.ValidationError(services.READ_ACCESS_REFUSAL)
        if "permissions" not in cleaned:
            return cleaned
        before = set(self.instance.permissions.all()) if self.instance.pk else set()
        after = set(cleaned["permissions"])
        if not (user.is_active and user.is_superuser):
            held = user.get_all_permissions() if user.is_active else set()
            beyond = sorted(services.perm_name(p) for p in before ^ after if services.perm_name(p) not in held)
            if beyond:
                self.add_error(
                    "permissions",
                    f"{user.get_username()} doesn't hold {', '.join(beyond)}: only someone holding a permission "
                    "(or a superuser) may give it to a group or take it off one.",
                )
        return cleaned
