"""Forms for metrics, dashboards and reports — the one write gate for the
HTML pages, REST and the generated MCP tools alike (CRUDView builds every
surface's form through ``build_form(..., user=)``, so ``user`` is always here).

Ownership is never a form field: a ``visibility`` choice (``personal`` /
``shared``) decides it, stamped from the requesting user. Only staff may
share. Omitting ``visibility`` on an edit keeps the current setting, so a
partial REST/MCP update can never silently flip a shared dashboard to
personal (or back).
"""

from __future__ import annotations

import copy
import json
from contextlib import nullcontext
from typing import Any, Optional, cast

from django import forms
from django.db import models
from django.urls import reverse
from django.utils import timezone

from apps.datasets.dateranges import RELATIVE_PERIODS, is_period
from apps.smallstack.scopes import writing_as

from .metrics import all_aggs_available
from .models import (
    MANUAL_DATASET,
    SOURCE_DATASET,
    SOURCE_MANUAL,
    SOURCE_RATE,
    Component,
    Dashboard,
    GoalList,
    Metric,
    Playlist,
    Report,
    free_slug,
    metric_key_from_name,
)

VISIBILITY_CHOICES = [("", "Keep as is"), ("personal", "Personal — only me"), ("shared", "Shared — everyone signed in")]

_JSON_ATTRS = {"rows": 6, "class": "vTextField dash-json", "spellcheck": "false"}


def readable_datasets(user: Any) -> list[tuple[str, str]]:
    """``[(key, label)]`` of the datasets *user* may build metrics on."""
    from apps.datasets.registry import all_defs, user_may_read

    if user is None or not getattr(user, "is_authenticated", False):
        # Nobody reads any (user_may_read), so don't ask a resolver: a form built
        # with no user is the MCP tool schema, built at startup before the
        # database may be ready (T2-8).
        return []
    # Hand-entered values are reached by a metric's source, not by building on them.
    usable = (d for d in all_defs() if user_may_read(d, user) and d.key != MANUAL_DATASET)
    return sorted(((d.key, d.label) for d in usable), key=lambda kv: kv[1].lower())


def grouped_dataset_choices(datasets: list[tuple[str, str]]) -> list[Any]:
    """*datasets* as ``Select`` choices: the app's own first, then the ones
    SmallStack ships (``smallstack_…``, staff-only unless a project opens one).
    A single kind stays a flat list: a heading over everything says nothing."""
    from apps.datasets.framework import is_framework_dataset

    app = [kv for kv in datasets if not is_framework_dataset(kv[0])]
    system = [kv for kv in datasets if is_framework_dataset(kv[0])]
    if not app or not system:
        return list(datasets)
    return [("This app's data", app), ("SmallStack system data", system)]


class _OwnedForm(forms.ModelForm):
    """Adds the ``visibility`` field and stamps ``owner`` before model validation
    (``clean()`` runs before ``_post_clean()``/``full_clean``, so the model's
    cross-checks — "is this metric visible to the dashboard's owner?" — see
    the owner the row will actually have)."""

    visibility = forms.ChoiceField(choices=VISIBILITY_CHOICES, required=False)
    #: The fields an HTML edit page shows (and its hidden ``opened`` records): a
    #: field the person left as they saw it keeps whatever is stored now. Empty =
    #: no edit page of its own sends ``opened``.
    SETTINGS: tuple[str, ...] = ()
    # REST and MCP had no way to archive (archived_at is read-only and was
    # silently ignored; DELETE removes the row for good). Hidden on the HTML
    # forms, which have their own Archive button; absent or empty changes nothing.
    archived = forms.NullBooleanField(
        required=False,
        widget=forms.HiddenInput,
        help_text="true archives it (out of lists and pickers, still drawn wherever it's used); false restores it. "
        "Leave it out to keep it as it is.",
    )

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.user = user
        instance = self.instance
        if instance.pk is None:
            cast(forms.ChoiceField, self.fields["visibility"]).choices = VISIBILITY_CHOICES[1:]
            self.initial.setdefault("visibility", "personal")
        else:
            self.initial.setdefault("visibility", "shared" if instance.owner_id is None else "personal")
        if not getattr(user, "is_staff", False):
            self.fields["visibility"].help_text = "Only staff can share."
        if "tags" in self.fields:
            self.fields["tags"].widget = forms.TextInput(
                attrs={"class": "vTextField", "placeholder": "ops, weekly review", "autocomplete": "off"}
            )
        if "slug" in self.fields:
            # An address is made from the name (clean): nobody has to type one.
            self.fields["slug"].required = False
        if instance.pk:
            # The row as this writer read it: save writes only what differs (Z1-1, Q3-5).
            self._loaded = {f.name: copy.deepcopy(_column(f, instance)) for f in instance._meta.concrete_fields}
        self.opened_value = ""

    def _post_clean(self) -> None:
        # The model's validation (scopes: what the writer may confirm, which
        # scope a row adopts) is this form's user's, whoever made the row.
        with writing_as(self.user) if self.user is not None else nullcontext():
            super()._post_clean()  # type: ignore[misc]

    def save(self, commit: bool = True) -> Any:
        with writing_as(self.user) if self.user is not None else nullcontext():
            return self._save(commit)

    def clean_slug(self) -> str:
        """The address of a dashboard, report, playlist or goal list.

        New: whatever was sent (an agent or the API may name one), or blank to
        have ``clean`` make it from the name. Existing: it stays put — renaming
        never moves a page, so links, embeds and playlists keep working — and
        only an administrator may change it on purpose (:func:`can_change_address`)."""
        from .models import can_change_address

        slug = (self.cleaned_data.get("slug") or "").strip()
        instance = self.instance
        if instance.pk is None:
            return slug
        if not slug or slug == instance.slug:
            return str(instance.slug)
        if not can_change_address(self.user):
            raise forms.ValidationError(
                "Only an administrator can change an address. It stays the same when the name changes."
            )
        return slug

    def clean_tags(self) -> str:
        from .models import join_tags, split_tags

        return join_tags(split_tags(self.cleaned_data.get("tags")))

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        assert cleaned is not None
        user = self.user
        choice = cleaned.get("visibility") or ""
        instance = self.instance
        if "slug" in self.fields and instance.pk is None and not cleaned.get("slug") and "slug" not in self.errors:
            # Made from the name, like a metric's key: site-health, then site-health-2.
            cleaned["slug"] = free_slug(type(instance), cleaned.get("name") or "")
        if user is None or not getattr(user, "is_authenticated", False):
            raise forms.ValidationError("Sign in to save this.")
        if instance.pk is None:
            choice = choice or "personal"
            instance.created_by = user
        if choice == "shared":
            if not getattr(user, "is_staff", False):
                self.add_error("visibility", "Only staff can share.")
            else:
                instance.owner = None
        elif choice == "personal":
            if instance.pk is None or instance.owner_id is None:
                instance.owner = user  # a new row, or staff taking a shared one personal
            # an existing personal row keeps its owner (only that owner can edit it)
        archived = cleaned.get("archived")
        if archived is not None and archived != instance.is_archived:
            instance.archived_at = timezone.now() if archived else None
        self._merge_opened(cleaned)  # after the owner is set from visibility: it may keep the stored one
        loaded = getattr(self, "_loaded", None)
        if loaded is not None and instance.owner_id == loaded.get("owner"):
            # What this write leaves as it read it isn't checked by the model (it
            # may have changed under it); a change of owner checks everything.
            instance.unwritten_fields = frozenset(
                name for name, value in cleaned.items() if name in loaded and value == loaded[name]
            )
        return cleaned

    #: The longest ``opened`` accepted: the page's own is a few hundred characters.
    OPENED_MAX = 20_000

    def _opened(self) -> Optional[dict[str, str]]:
        """The ``opened`` the settings page posted, checked strictly (Q2-1): a
        JSON object of setting name to text, of bounded size. None when it wasn't
        sent; a form error (never a 500) when it isn't that."""
        raw = self.data.get("opened") if hasattr(self.data, "get") else None
        if raw in (None, ""):
            return None
        problem = "opened: send it as the edit page renders it (a JSON object of text values), or leave it out."
        if not isinstance(raw, str) or len(raw) > self.OPENED_MAX:
            self.add_error(None, problem)
            return None
        try:
            opened = json.loads(raw)
        except (ValueError, RecursionError):
            self.add_error(None, problem)
            return None
        if not isinstance(opened, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and k in self.SETTINGS for k, v in opened.items()
        ):
            self.add_error(None, problem)
            return None
        return opened

    def _merge_opened(self, cleaned: dict[str, Any]) -> None:
        """The settings page's save against what changed since it was opened
        (Q1-1): a field the person left as they saw it keeps the stored value
        (someone else's change stays); a field they changed that someone else
        changed too is a conflict, so neither change is lost silently — unless
        both chose the same value (Q2-6). Values compare as the page shows them,
        line endings and outer spaces aside (Q2-2: a browser posts CRLF)."""
        self._person_changed: list[str] = []
        opened = self._opened()
        if opened is None or not self.instance.pk:
            return
        loaded = getattr(self, "_loaded", {})
        moved: list[str] = []
        for name in self.SETTINGS:
            if name not in opened or name not in self.fields or name not in self.data:
                continue  # not on this page (the address, for most people): nothing posted to compare
            was = _shown(opened[name])
            posted = self._posted(name)
            now = self._canon(name, self.get_initial_for_field(self.fields[name], name))
            if posted == was or posted == now:
                # Untouched (or the same choice someone else made): the stored value
                # stays and is never written, so neither a change made meanwhile nor
                # the browser's CRLF copy of a multi-line text replaces it (Q3-1).
                if name == "visibility":
                    self.instance.owner_id = loaded.get("owner")
                elif name in loaded:
                    cleaned[name] = loaded[name]
            else:
                self._person_changed.append(name)
                if now != was:
                    moved.append(str(self[name].label).lower())
        if moved:
            from .models import STALE_SETTINGS_MESSAGE

            self.conflict = True
            # On the dashboard settings page under its hidden version (shown with the
            # reload link); elsewhere form-wide, the template adding the link.
            self.add_error(
                "version" if "version" in self.fields else None,
                STALE_SETTINGS_MESSAGE.format(kind=self.instance._meta.verbose_name, fields=", ".join(moved)),
            )

    @property
    def changed_data(self) -> list[str]:  # type: ignore[override]
        """What this save changes, for the audit record (Q2-3): the settings the
        person changed on the page (never someone else's change it kept), and
        never the bookkeeping inputs ``version`` / ``opened``."""
        base = [n for n in super().changed_data if n not in ("version", "opened")]
        if self.data.get("opened") and hasattr(self, "_person_changed"):
            settings = set(self.SETTINGS)
            return [n for n in base if n not in settings or n in self._person_changed]
        return base

    def _recheck_settings(self, obj: Any) -> None:
        """Inside the write: the settings this page changed are still as this
        request read them, or the save is a Conflict (a second page or an agent
        saved the same field in the meantime; Q1-1)."""
        changed = getattr(self, "_person_changed", [])
        if not changed:
            return
        from apps.smallstack.exceptions import Conflict

        from .models import STALE_SETTINGS_MESSAGE

        columns = ["owner" if name == "visibility" else name for name in changed]
        current = type(obj).objects.select_for_update().filter(pk=obj.pk).values(*columns).first() or {}
        loaded = getattr(self, "_loaded", {})
        moved = [
            str(self[name].label).lower()
            for name, column in zip(changed, columns)
            # Moved since this request read it, to something other than what this save writes.
            if current.get(column) != loaded.get(column) and current.get(column) != _column_value(obj, column)
        ]
        if moved:
            raise Conflict(STALE_SETTINGS_MESSAGE.format(kind=obj._meta.verbose_name, fields=", ".join(moved)))

    def _also_written(self, changed: list[str]) -> list[str]:
        """Columns a subclass's save also writes when *changed* are written."""
        return []

    def _save(self, commit: bool = True) -> Any:
        """Write only the columns this form changed, measured against the row as
        the writer read it (Z1-1; for every kind since Q3-5): a write never puts
        back what it merely carried along from an earlier read, so two writes at
        the same moment each keep the other's change. On an edit page, the
        settings the person changed are checked again under the row lock
        (_recheck_settings). A dashboard's layout ``version`` is compared inside
        the save too (Dashboard.save)."""
        if not self.instance.pk or not commit:
            return super().save(commit)
        obj = super().save(commit=False)
        loaded = getattr(self, "_loaded", None)
        if loaded is None:  # not read through __init__ (never in practice): write it all
            obj.save()
        else:
            changed = [
                f.name for f in obj._meta.concrete_fields if f.name != "id" and _column(f, obj) != loaded.get(f.name)
            ]
            changed += [c for c in self._also_written(changed) if c not in changed]
            if "updated_at" not in changed:
                changed.append("updated_at")
            from django.db import transaction

            with transaction.atomic():
                self._recheck_settings(obj)
                obj.save(update_fields=changed)
        self._save_m2m()  # type: ignore[attr-defined]  # ModelForm's own, after save(commit=False)
        return obj

    def _remember_opened(self) -> None:
        """What the edit page shows now, sent back with the save as a hidden
        ``opened`` input (Q1-1; every kind since Q3-5 / Q4-2)."""
        self.opened_value = ""
        if self.instance.pk and not self.is_bound:
            self.opened_value = json.dumps(
                {f: self._canon(f, self[f].value()) for f in self.SETTINGS if f in self.fields}
            )

    def _canon(self, name: str, value: Any) -> str:
        """*value* of field *name* as text to compare: JSON canonically, a list
        of choices sorted, other text with line endings and outer spaces aside."""
        field = self.fields.get(name)
        if isinstance(field, forms.JSONField):
            if isinstance(value, str):
                try:
                    value = json.loads(value) if value.strip() else None
                except ValueError:
                    return _shown(value)
            return json.dumps(value, sort_keys=True) if value not in (None, "") else ""
        if isinstance(field, forms.MultipleChoiceField):
            items = value if isinstance(value, (list, tuple)) else ([] if value in (None, "") else [value])
            return ",".join(sorted(str(v) for v in items))
        return _shown(value)

    def _posted(self, name: str) -> str:
        field = self.fields.get(name)
        if isinstance(field, forms.MultipleChoiceField) and hasattr(self.data, "getlist"):
            return self._canon(name, self.data.getlist(name))
        return self._canon(name, self.data.get(name))



class MetricForm(_OwnedForm):
    # A CharField with a per-user Select widget, not a ChoiceField: the API
    # schema / OpenAPI are built without a user, and an empty choice list
    # there would be an invalid ``enum: []``. clean_dataset is the gate.
    dataset = forms.CharField(
        max_length=100, required=False, help_text="The dataset this metric reads (a @dataset key)."
    )
    numerator = forms.CharField(max_length=80, required=False, help_text="A rate's top: the metric being divided.")
    denominator = forms.CharField(
        max_length=80, required=False, help_text="A rate's bottom: the metric it's divided by."
    )

    class Meta:
        model = Metric
        fields = [
            "name",
            "key",
            "description",
            "source",
            "dataset",
            "numerator",
            "denominator",
            "filter_tree",
            "agg",
            "measure",
            "period_field",
            "format",
            "unit",
            "thresholds",
            "empty_as_no_data",
            "tags",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "vTextField"}),
            "key": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "vTextField"}),
            "filter_tree": forms.Textarea(attrs=_JSON_ATTRS),
            "measure": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "period_field": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "unit": forms.TextInput(attrs={"class": "vTextField"}),
            "thresholds": forms.Textarea(attrs={**_JSON_ATTRS, "rows": 3}),
        }

    #: A scripted create (REST, MCP, sc) leaves agg out rather than filling in the
    #: model's "count": its default depends on the source (clean_agg).
    unfilled_defaults = ("agg",)

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        choices = readable_datasets(user)
        current = self.instance.dataset
        if current and current not in dict(choices):
            choices.append((current, f"{current} (unavailable)"))
        self.fields["dataset"].widget = forms.Select(
            choices=[("", "— pick a dataset —"), *grouped_dataset_choices(choices)]
        )
        # Callers from before there were sources, and PATCHes, leave it out.
        self.fields["source"].required = False
        # Left out, the roll-up follows the source (clean_agg): a scripted create
        # doesn't fill in the model's "count" for it (unfilled_defaults).
        self.fields["agg"].required = False
        parts = [
            (m.key, m.name)
            for m in Metric.objects.visible_to(user).active().exclude(source=SOURCE_RATE).exclude(pk=self.instance.pk)
        ]
        self.fields["numerator"].widget = forms.Select(choices=[("", "— pick a metric —"), *parts])
        self.fields["denominator"].widget = forms.Select(choices=[("", "— pick a metric —"), *parts])
        # An empty JSON container is a legitimate value (no filter / no rules).
        self.fields["filter_tree"].required = False
        self.fields["thresholds"].required = False
        # The key is made from the name when left out, and is permanent after:
        # dashboards, reports and {% metric_card %} refer to the metric by it.
        self.fields["key"].required = False

    def clean_key(self) -> str:
        key = (self.cleaned_data.get("key") or "").strip()
        if self.instance.pk:
            if key and key != self.instance.key:
                raise forms.ValidationError(
                    "A metric's key can't change: dashboards, reports and templates refer to it."
                )
            return self.instance.key
        return key

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        if not self.instance.pk and not cleaned.get("key") and cleaned.get("name"):
            cleaned["key"] = metric_key_from_name(cleaned["name"])
        return cleaned

    def clean_filter_tree(self) -> Any:
        return self.cleaned_data.get("filter_tree") or {}

    def clean_thresholds(self) -> Any:
        return self.cleaned_data.get("thresholds") or []

    def clean_source(self) -> str:
        return self.cleaned_data.get("source") or self.instance.source or SOURCE_DATASET

    def clean_agg(self) -> str:
        """A hand-entered metric rolls up its entries with one of MANUAL_AGGS.
        Asked for another (``count``), it was saved as ``latest`` without a
        word (OPS51); now that's refused with the ones it takes. Left out, it is
        ``latest`` for a hand-entered metric and ``count`` for the rest. A
        source changed to manual keeps working: an agg it didn't send (the
        stored one) still becomes ``latest``."""
        from .metrics import MANUAL_AGGS

        agg = self.cleaned_data.get("agg") or ""
        source = self.cleaned_data.get("source") or self.instance.source or SOURCE_DATASET
        if source != SOURCE_MANUAL:
            return agg or "count"
        allowed = [key for key, _label in MANUAL_AGGS]
        asked = agg and (not self.instance.pk or agg != self.instance.agg)
        if asked and agg not in allowed:
            raise forms.ValidationError(
                f"A metric entered by hand rolls up its values with {', '.join(allowed)}, not {agg!r} "
                "(latest suits a reading such as CSAT or headcount, sum an amount such as spend)."
            )
        return agg if agg in allowed else "latest"

    def clean_dataset(self) -> str:
        from apps.datasets.registry import get_def, user_may_read

        if self.cleaned_data.get("source") != SOURCE_DATASET:
            return ""  # the model sets it: normalise_source
        key = self.cleaned_data.get("dataset") or ""
        dfn = get_def(key)
        if dfn is None or key == MANUAL_DATASET or not user_may_read(dfn, self.user):
            raise forms.ValidationError("Pick a dataset you can read.")
        return key


class CoverInput(forms.ClearableFileInput):
    """The picture as a thumbnail with Replace / Remove, instead of Django's
    "Currently: <url>" text. Field names (``cover_image``,
    ``cover_image-clear``) are unchanged, so cleaned data is identical."""

    template_name = "dashboards/widgets/cover_input.html"


class DashboardForm(_OwnedForm):
    #: A save that hands the dashboard over clears its shares (Dashboard._save_row),
    #: so the edit page's version covers them (row_versions.form_many_to_many).
    row_version_many_to_many = ("shared_with",)
    default_period = forms.ChoiceField(required=False)
    # Not stored: the layout's fingerprint as the writer read it (``version`` on
    # get_dashboard / the board's REST read). Sent, a dashboard changed since is a
    # conflict (409) instead of a silent undo of someone else's change (W3-2).
    version = forms.CharField(
        required=False,
        widget=forms.HiddenInput,
        help_text="The layout's version as you read it (get_dashboard's version). Send it with a layout: if the "
        "dashboard has changed since, the write is refused (409) rather than undoing that change.",
    )
    # The settings page also posts ``opened``: the settings as it showed them when
    # it was opened (Q1-1). It is read from the raw POST, not declared as a field,
    # so it isn't offered to REST or MCP callers (Q2-1): see _merge_opened.

    #: What the settings page edits (and ``opened`` records).
    SETTINGS = (
        "name",
        "description",
        "about",
        "cover_alt",
        "default_period",
        "refresh_seconds",
        "visibility",
        "tags",
        "slug",
    )

    class Meta:
        model = Dashboard
        fields = [
            "name",
            "slug",
            "description",
            "about",
            "cover_image",
            "cover_alt",
            "default_period",
            "refresh_seconds",
            "layout",
            "tags",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "vTextField"}),
            "slug": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "vTextField"}),
            "about": forms.Textarea(attrs={"rows": 4, "class": "vTextField", "maxlength": "1000"}),
            "cover_image": CoverInput(attrs={"accept": "image/png,image/jpeg,image/gif,image/webp"}),
            "cover_alt": forms.TextInput(attrs={"class": "vTextField", "placeholder": "Describe the picture"}),
            "layout": forms.Textarea(attrs=_JSON_ATTRS),
        }

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        cast(forms.ChoiceField, self.fields["default_period"]).choices = [("", "All time"), *RELATIVE_PERIODS]
        # The labels the settings page shows, so a conflict names a field as the
        # person saw it (Q2-6): "address", "refresh every (seconds)".
        for name, label in (("slug", "Address"), ("refresh_seconds", "Refresh every (seconds)")):
            if name in self.fields:
                self.fields[name].label = label
        self._remember_opened()  # after the labels: a conflict names fields as the page does
        if self.instance.pk and not self.is_bound:
            # The settings page carries the version it opened on (Y1-1).
            from .boards import layout_version

            self.fields["version"].initial = layout_version(self.instance.layout)
        if self.is_bound and "layout" not in self.data:
            # The settings page has no layout field — cards are arranged on the
            # dashboard. Leaving the field out keeps a save from overwriting a
            # layout changed meanwhile. REST and MCP always send one (PATCH
            # merges the stored layout in).
            del self.fields["layout"]
            self.instance.layout_unwritten = True  # nor checked: it isn't this save's
            return
        self.fields["layout"].required = False
        self.fields[
            "layout"
        ].help_text = (
            "Usually edited on the dashboard itself (Edit layout). The JSON is here for agents and power users: "
            'a list of cells on a 12-column grid, {"id", "type", "x", "y", "w", "h", "title"?, "options"?, '
            '"use_period"?} plus one source: dataset + filter_tree + agg/measure + period_field (the card '
            "filters a dataset of its own), metric (a saved metric's key, single-value designs), or component "
            "(a saved card's key). A write replaces the whole list. Types and their options: "
            "GET /smallstack/dashboards/api/components/."
        )

    def clean_default_period(self) -> str:
        return self.cleaned_data.get("default_period") or ""

    def clean_layout(self) -> Any:
        layout = self.cleaned_data.get("layout")
        if layout is None and self.data.get("layout") in (None, "null") and self.instance.layout:
            # PATCH {"layout": null} answered 200 and removed every card.
            raise forms.ValidationError("layout: null would remove every card; send [] to empty the dashboard.")
        from .boards import guard_unreadable

        # A card whose data this writer can't read was shown to them without its
        # definition: it is written back as stored, never erased (W3-1).
        layout, problems = guard_unreadable(self.instance.layout if self.instance.pk else [], layout or [], self.user)
        if problems:
            raise forms.ValidationError(problems)
        return layout

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        version = (cleaned.get("version") or "").strip()
        # Checked only for a write that sends the layout: a save that doesn't edit
        # it (the settings page) leaves it alone instead (see save).
        if version and self.instance.pk and "layout" in self.fields:
            from .boards import layout_version
            from .models import Dashboard

            stored = Dashboard.objects.filter(pk=self.instance.pk).values_list("layout", flat=True).first()
            # Checked again inside the write's transaction (Dashboard.save): this
            # early check only answers fast; two writers can both pass it (X1-1).
            self.instance.expected_version = version
            if version != layout_version(stored):
                #: Read by the REST and MCP writes: a 409 / a "conflict" refusal.
                self.conflict = True
                from .models import STALE_LAYOUT_MESSAGE

                self.add_error("version", STALE_LAYOUT_MESSAGE)
        if self.instance.system_key:
            # A page is built on it (/smallstack/): it stays shared, whatever was posted.
            self.instance.owner = None
            self.errors.pop("visibility", None)
        return cleaned

    def _also_written(self, changed: list[str]) -> list[str]:
        if "owner" in changed:
            return ["shared_with_everyone"]  # set by the save when a dashboard changes hands
        return []


def _shown(value: Any) -> str:
    """A form value as the page shows it, for comparing what was opened with
    what is posted and what is stored: line endings and outer spaces aside (a
    browser posts a textarea with CRLF; Q2-2), None as ""."""
    if value is None:
        return ""
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _column_value(obj: Any, column: str) -> Any:
    return obj.owner_id if column == "owner" else getattr(obj, column, None)


def _column(field: Any, obj: Any) -> Any:
    """A column's value for comparing (a file by its name)."""
    value = field.value_from_object(obj)
    return getattr(value, "name", value) if isinstance(field, models.FileField) else value


class DashboardPictureForm(forms.ModelForm):
    """Just the picture: what the REST picture route and the MCP tool bind, so
    an upload is checked exactly as on the settings page (extension, size,
    and Pillow opening it as an image)."""

    class Meta:
        model = Dashboard
        fields = ["cover_image", "cover_alt"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["cover_image"].required = True


class PeriodsField(forms.MultipleChoiceField):
    """The listed periods as checkboxes, plus any generic ``last_<N>`` /
    ``next_<N>`` an agent sends."""

    def valid_value(self, value: Any) -> bool:
        return is_period(value)


class ReportForm(_OwnedForm):
    periods = PeriodsField(
        choices=RELATIVE_PERIODS,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="One column per period. None = a single “All time” column.",
    )

    class Meta:
        model = Report
        fields = ["name", "slug", "description", "items", "periods", "tags"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "vTextField"}),
            "slug": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "vTextField"}),
            "items": forms.Textarea(attrs=_JSON_ATTRS),
        }

    SETTINGS = ("name", "description", "items", "periods", "tags", "visibility", "slug")

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        self.fields["items"].required = False
        self._remember_opened()

    def clean_items(self) -> Any:
        return self.cleaned_data.get("items") or []

    def clean_periods(self) -> list[str]:
        raw = self.cleaned_data.get("periods") or []
        return list(raw)


class PlaylistForm(_OwnedForm):
    class Meta:
        model = Playlist
        fields = ["name", "slug", "description", "items", "seconds", "loop", "auto_start", "tags"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "vTextField"}),
            "slug": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "vTextField"}),
            "items": forms.Textarea(attrs=_JSON_ATTRS),
            "seconds": forms.NumberInput(attrs={"class": "vTextField", "min": 5, "max": 3600}),
        }

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        self.fields["items"].required = False

    def clean_items(self) -> Any:
        return self.cleaned_data.get("items") or []


class GoalListForm(_OwnedForm):
    """A goal list. ``sections`` is JSON — the goals editor writes it, agents
    send it; ``GoalList.clean`` (``goals.normalize_sections``) is the gate."""

    default_period = forms.ChoiceField(required=False)

    class Meta:
        model = GoalList
        fields = ["name", "slug", "description", "default_period", "sections", "tags"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "vTextField"}),
            "slug": forms.TextInput(attrs={"class": "vTextField", "spellcheck": "false"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "vTextField"}),
            "sections": forms.HiddenInput(),
        }

    SETTINGS = ("name", "description", "default_period", "sections", "tags", "visibility", "slug")

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        cast(forms.ChoiceField, self.fields["default_period"]).choices = [("", "All time"), *RELATIVE_PERIODS]
        self.fields["sections"].required = False
        self._remember_opened()

    def clean_sections(self) -> Any:
        return self.cleaned_data.get("sections") or []


class AddGoalForm(forms.Form):
    """One goal for a metric or a single-stat card, added to a section of a
    goal list the user may edit — the "Add to goals" dialog."""

    goal_list = forms.ChoiceField(label="Goal list")
    section = forms.CharField(
        max_length=120, required=False, help_text="A section of the list, or a new one. Blank = the end of the list."
    )
    label = forms.CharField(max_length=120, required=False, help_text="Blank = the metric's or card's name.")
    op = forms.ChoiceField(label="Target", choices=[])
    value = forms.FloatField(required=False)
    value2 = forms.FloatField(required=False, label="and")
    warn_op = forms.ChoiceField(label="At risk", required=False, choices=[])
    warn_value = forms.FloatField(required=False)
    warn_value2 = forms.FloatField(required=False, label="and")
    period = forms.ChoiceField(required=False, help_text="Blank = the goal list's period.")
    note = forms.CharField(max_length=280, required=False, widget=forms.Textarea(attrs={"rows": 2}))

    OPS = [
        (">=", "at least (≥)"),
        (">", "more than (>)"),
        ("<=", "at most (≤)"),
        ("<", "less than (<)"),
        ("=", "exactly (=)"),
        ("!=", "not (≠)"),
        ("between", "between"),
    ]

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        from .goals import goal_list_choices

        for name in ("op", "warn_op", "period"):
            self.fields[name].widget.attrs["class"] = "vTextField"

        self.user = user
        self.lists = goal_list_choices(user)
        cast(forms.ChoiceField, self.fields["goal_list"]).choices = [
            (g["slug"], g["name"] + ("" if g["shared"] else " (personal)")) for g in self.lists
        ]
        cast(forms.ChoiceField, self.fields["op"]).choices = self.OPS
        cast(forms.ChoiceField, self.fields["warn_op"]).choices = [("", "No at-risk line"), *self.OPS]
        cast(forms.ChoiceField, self.fields["period"]).choices = [
            ("", "The list's period"),
            ("all", "All time"),
            *RELATIVE_PERIODS,
        ]

    def _rule(self, op: str, value: Any, value2: Any, field: str) -> dict[str, Any] | None:
        if not op:
            return None
        if value is None:
            self.add_error(field, "Enter a number.")
            return None
        if op == "between":
            if value2 is None:
                self.add_error(f"{field}2", "Enter the upper number.")
                return None
            return {"op": op, "value": [value, value2]}
        return {"op": op, "value": value}

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        assert cleaned is not None
        cleaned["target"] = self._rule(cleaned.get("op") or "", cleaned.get("value"), cleaned.get("value2"), "value")
        cleaned["warn"] = self._rule(
            cleaned.get("warn_op") or "", cleaned.get("warn_value"), cleaned.get("warn_value2"), "warn_value"
        )
        return cleaned

    def chosen_list(self) -> GoalList:
        return GoalList.objects.editable_by(self.user).get(slug=self.cleaned_data["goal_list"])

    def goal(self, source: str, key: str) -> dict[str, Any]:
        data = self.cleaned_data
        goal: dict[str, Any] = {source: key, "target": _whole(data["target"])}
        if data.get("warn"):
            goal["warn"] = _whole(data["warn"])
        for name in ("label", "period", "note"):
            if data.get(name):
                goal[name] = data[name]
        return goal


def _whole(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule's numbers as ints where they are whole (95.0 → 95), so the
    stored JSON reads the way it was typed."""

    def tidy(v: float) -> float | int:
        return int(v) if float(v).is_integer() else v

    value = rule["value"]
    return {"op": rule["op"], "value": [tidy(v) for v in value] if isinstance(value, list) else tidy(value)}


def goal_editor_data(user: Any, owner_id: Any) -> dict[str, Any]:
    """What the goals editor offers: the metrics and one-number cards a list
    owned by *owner_id* may hold (shared ones, and the owner's), with each
    metric's format and a suggested target; the operators; the periods."""
    from django.db.models import Q

    from .components import get_component_type
    from .goals import scales_with_time, suggest_target

    allowed = Q(owner__isnull=True) | Q(owner_id=owner_id) if owner_id else Q(owner__isnull=True)
    metrics = list(Metric.objects.visible_to(user).active().filter(allowed).order_by("name"))
    by_key = {m.key: m for m in metrics}
    cards = []
    for c in Component.objects.visible_to(user).active().filter(allowed).order_by("name"):
        ct = get_component_type(c.type)
        if ct is not None and ct.single_value and c.metric:
            m = by_key.get(c.metric)
            cards.append(
                {
                    "key": c.key,
                    "name": c.name,
                    "metric": c.metric,
                    "shared": c.owner_id is None,
                    "format": ((c.options or {}).get("style") or {}).get("format") or (m.format if m else "number"),
                    "unit": ((c.options or {}).get("style") or {}).get("unit") or (m.unit if m else ""),
                    "scales": scales_with_time(m),
                }
            )
    return {
        "metrics": [
            {
                "key": m.key,
                "name": m.name,
                "shared": m.owner_id is None,
                "format": m.format,
                "unit": m.unit,
                "suggest": suggest_target(m),
                "scales": scales_with_time(m),
            }
            for m in metrics
        ],
        "cards": cards,
        "ops": [[k, label] for k, label in AddGoalForm.OPS],
        "periods": [["all", "All time"], *[[k, str(label)] for k, label in RELATIVE_PERIODS]],
    }


def playlist_dashboard_choices(user: Any) -> list[dict[str, Any]]:
    """The dashboards a playlist editor may pick from: every one *user* can
    open, flagged ``shared`` so the editor can offer only shared ones to a
    shared playlist (``normalize_items`` enforces the same rule)."""
    return [
        {"slug": d.slug, "name": d.name, "shared": d.owner_id is None, "mine": d.owner_id == getattr(user, "pk", None)}
        for d in Dashboard.objects.visible_to(user).active().order_by("name")
        if d.owner_id is None or d.owner_id == getattr(user, "pk", None)
    ]


def playlist_goal_choices(user: Any) -> list[dict[str, Any]]:
    """The goal lists a playlist editor may pick from, flagged like
    :func:`playlist_dashboard_choices`."""
    return [
        {"slug": g.slug, "name": g.name, "shared": g.owner_id is None, "mine": g.owner_id == getattr(user, "pk", None)}
        for g in GoalList.objects.visible_to(user).active().order_by("name")
        if g.owner_id is None or g.owner_id == getattr(user, "pk", None)
    ]


class ComponentForm(_OwnedForm):
    """A saved card. The key is made from the name (``Component.clean``);
    ``options`` is the type's options as JSON — the builder writes it, agents
    send it. The source is a metric (``metric``) or the card's own
    (``dataset`` + ``filter_tree`` + ``agg``/``measure`` + ``period_field``):
    the builder draws the dataset picker, the filter editor and the roll-up
    over these fields, as the metric form does (component-builder.js)."""

    SETTINGS = (
        "name", "description", "type", "metric", "dataset", "filter_tree", "agg", "measure", "period_field",
        "options", "tags", "visibility",
    )

    class Meta:
        model = Component
        fields = [
            "name", "description", "type", "metric", "dataset", "filter_tree", "agg", "measure", "period_field",
            "options", "tags",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "vTextField"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "vTextField"}),
            "options": forms.HiddenInput(),
            "filter_tree": forms.HiddenInput(),
            "dataset": forms.Select(attrs={"class": "vTextField", "id": "cb-dataset"}),
            "agg": forms.Select(attrs={"class": "vTextField", "id": "cb-agg"}),
            "measure": forms.HiddenInput(attrs={"id": "cb-measure"}),
            "period_field": forms.HiddenInput(attrs={"id": "cb-period-field"}),
        }
        error_messages = {"options": {"invalid": 'Options must be a JSON object, e.g. {"limit": 8}.'}}

    def __init__(self, *args: Any, user: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        from .components import component_types

        types = [(ct.key, ct.label) for ct in component_types() if ct.may_show(user)]
        current = self.instance.type
        if current and current not in dict(types):
            types.append((current, f"{current} (unavailable)"))
        self.fields["type"].widget = forms.Select(choices=types)
        for name in ("metric", "options", "dataset", "filter_tree", "agg", "measure", "period_field"):
            self.fields[name].required = False
        datasets = readable_datasets(user)
        current_ds = self.instance.dataset or (self.initial.get("dataset") or "")
        if current_ds and current_ds not in dict(datasets):
            datasets.append((current_ds, f"{current_ds} (unavailable)"))
        self.fields["dataset"].widget.choices = [("", "Choose a dataset…"), *grouped_dataset_choices(datasets)]
        self.fields["agg"].widget.choices = [(k, label) for k, label in all_aggs_available() if k != "latest"]
        self._remember_opened()

    def clean_filter_tree(self) -> Any:
        tree = self.cleaned_data.get("filter_tree")
        return tree if isinstance(tree, dict) else {}

    def clean_dataset(self) -> str:
        key = self.cleaned_data.get("dataset") or ""
        if key and key not in dict(readable_datasets(self.user)):
            raise forms.ValidationError("Pick a dataset you can read.")
        return key

    def clean_type(self) -> str:
        from .components import get_component_type

        key = self.cleaned_data.get("type") or ""
        ct = get_component_type(key)
        if ct is None or not ct.may_show(self.user):
            raise forms.ValidationError("Pick a card type you can use.")
        return key

    #: REST PATCH and MCP update_component merge ``options`` key by key, as
    #: ``dashboard_update_card`` does on a dashboard's card (G4-1): a key left out
    #: stays, ``null`` removes one, ``options: null`` clears them. PUT replaces.
    merged_json_fields = ("options",)

    def clean_options(self) -> Any:
        options = self.cleaned_data.get("options")
        # The field has already read the JSON text once (a string sent over REST
        # or MCP is that text). Whatever isn't an object now — a list, even an
        # empty one, a number, text, an object encoded twice — is refused, not
        # stored or taken as "no options" (G5-4, G7-2). Only null clears them.
        sent_blank = self.instance.pk and self.data.get("options") == ""
        if options is None and not sent_blank:
            options = {}
        if not isinstance(options, dict):
            raise forms.ValidationError('Options must be a JSON object, e.g. {"limit": 8}.')
        if isinstance(options, dict):
            # An option set to null is removed, as on a dashboard card (G2-2).
            options = {k: v for k, v in options.items() if v is not None}
        stored = self.instance.options if self.instance.pk else None
        # Only the builder (its form marks itself) is excused for not sending a
        # publish: it has no field for one. An agent's options are what it sends.
        builder = self.data.get("builder") == "1"
        had_publish = isinstance(stored, dict) and stored.get("publish") not in (None, "")
        if builder and had_publish and isinstance(stored, dict) and isinstance(options, dict):
            from .components import sent_channel, without_defaults

            kind = self.cleaned_data.get("type") or self.instance.type
            inert = not sent_channel({"type": kind, "options": stored})
            # Read alike: the type's defaults, which the builder fills in (G11-1).
            unpublished = {k: v for k, v in stored.items() if k != "publish"}
            if inert and without_defaults(kind, options) == without_defaults(kind, unpublished):
                # The builder shows no field for a publish its card can't send, so it
                # never sends one: that alone isn't a change. A design change drops it
                # (Component.clean); a rename keeps the card as stored (G1-7). Over
                # REST or MCP, options without it clear it (G2-2).
                return stored
        return options


def builder_payload(user: Any, owner_id: Any) -> dict[str, Any]:
    """What the component builder offers *user*: the card types (with the
    dataset capabilities each needs), the datasets *user* may filter (with
    their capabilities), the metrics a card owned by *owner_id* may draw
    (shared ones and the owner's) with their datasets' capabilities and their
    definitions (a chart can start from a metric's filter), and — for staff —
    the published widgets."""
    from apps.datasets.capabilities import REASONS
    from apps.datasets.core import get_dataset

    from .boards import definition_unreadable
    from .components import components_payload

    payload = components_payload(user)
    payload["types"] = [t for t in payload["types"] if not t.get("staff_only") or getattr(user, "is_staff", False)]
    from django.db.models import Q

    caps: dict[str, list[str]] = {}

    def caps_of(key: str) -> list[str]:
        if key not in caps:
            ds = get_dataset(key)
            try:
                caps[key] = sorted(ds.capabilities()) if ds is not None else []
            except Exception:  # noqa: BLE001 — a broken dataset greys its cards out, it doesn't break the page
                caps[key] = []
        return caps[key]

    payload["datasets"] = [
        {"key": key, "label": label, "caps": caps_of(key), "access": _dataset_access(key)}
        for key, label in readable_datasets(user)
    ]
    allowed = Q(owner__isnull=True) | Q(owner_id=owner_id) if owner_id else Q(owner__isnull=True)
    metrics = Metric.objects.visible_to(user).active().filter(allowed)
    out = []
    for m in metrics.order_by("name"):
        caps_of(m.dataset)
        # Hand-entered values and rates have dates but nothing to group by. A
        # date column is only any use to a chart over time when the metric is
        # read over it: the period field, set on the metric's form.
        dataset_caps = caps[m.dataset] if m.source == SOURCE_DATASET else ["date"]
        out.append(
            {
                "key": m.key,
                "name": m.name,
                "dataset": m.dataset,
                "caps": dataset_caps if m.period_field else [c for c in dataset_caps if c != "date"],
                "no_period": "date" in dataset_caps and not m.period_field,
                "edit_url": reverse("dashboards/metrics-update", kwargs={"pk": m.pk}) if m.can_edit(user) else "",
                "shared": m.owner_id is None,
                "thresholds": m.thresholds or [],
                "format": m.format,
                "unit": m.unit,
                # Its definition, for a card that starts from this metric's filter
                # and goes on to filter the dataset itself (a chart).
                "definition": {
                    "dataset": m.dataset,
                    "filter_tree": m.filter_tree or {},
                    "agg": m.agg,
                    "measure": m.measure,
                    "period_field": m.period_field,
                }
                # ...unless its data is closed to this person: no definition to copy (Y1-4).
                if m.source == SOURCE_DATASET and not definition_unreadable(m, user)
                else None,
            }
        )
    payload["metrics"] = out
    # Which of the metric pickers' groups (Personal, Shared) have anything in them,
    # so the template draws no empty <optgroup>. The *_def pair is the "start from
    # a metric's filter" picker's: only metrics over a dataset have a filter to copy.
    payload["metric_groups"] = {
        "personal": any(not m["shared"] for m in out),
        "shared": any(m["shared"] for m in out),
        "personal_def": any(not m["shared"] and m["definition"] for m in out),
        "shared_def": any(m["shared"] and m["definition"] for m in out),
    }
    payload["reasons"] = dict(REASONS)  # why a design is dimmed: "needs a date column"
    payload["aggs"] = [[k, label] for k, label in all_aggs_available() if k != "latest"]
    return payload


def _dataset_access(key: str) -> str:
    """"staff" or "auth": who may read the dataset, for the picker's note."""
    from apps.datasets.registry import get_def

    dfn = get_def(key)
    return str(getattr(dfn, "access", "") or "") if dfn is not None else ""
