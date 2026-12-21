"""Forms for the API admin pages."""

from __future__ import annotations

from django import forms

from apps.smallstack.models import RateLimitPolicy


class RateLimitPolicyForm(forms.ModelForm):
    """The site's API rate limits (/smallstack/api/limits/)."""

    class Meta:
        model = RateLimitPolicy
        fields = ["enabled", "read_per_minute", "write_per_minute", "staff_multiplier"]
        labels = {
            "enabled": "Limit API tokens",
            "read_per_minute": "Reads a minute",
            "write_per_minute": "Writes a minute",
            "staff_multiplier": "Staff tokens get",
        }
        widgets = {
            "read_per_minute": forms.NumberInput(attrs={"class": "vTextField", "min": 0}),
            "write_per_minute": forms.NumberInput(attrs={"class": "vTextField", "min": 0}),
            "staff_multiplier": forms.NumberInput(attrs={"class": "vTextField", "min": 1, "max": 100}),
        }

    def clean_staff_multiplier(self) -> int:
        value = int(self.cleaned_data["staff_multiplier"])
        if value < 1:
            raise forms.ValidationError("At least 1 (the same limits as everyone).")
        return value
