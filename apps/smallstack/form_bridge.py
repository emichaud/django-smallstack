"""Bridge scripted payloads (REST JSON, MCP args, ``sc`` CLI flags) into ModelForm data.

Django ModelForms speak HTML-form semantics: every value is a string, an
unchecked checkbox means False, and an omitted field is "blank". Scripted
surfaces speak data semantics: JSON arrays are arrays, booleans are booleans,
and an omitted field means "use the model default" (create) or "keep the
current value" (partial update). Historically each scripted surface hand-rolled
this translation by stringifying everything into a QueryDict, which produced
three real bugs:

- JSONField round-trip: ``model_to_dict`` yields the *Python* value (``['*']``),
  ``str()`` turns it into ``"['*']"`` (single quotes), and re-validation fails
  with "Enter a valid JSON." — so a partial update touching any *other* field
  broke on a populated JSONField.
- Native JSON rejection: a REST/MCP client sending ``"event_filter": ["*"]``
  (exactly what GET returns) had the list split into a multi-value string,
  failing the same way. Only double-encoded strings worked.
- Silent default loss: an omitted BooleanField became False (the unchecked-
  checkbox mechanic) even when the model default is True — which silently
  turned off ``require_signature``-style security defaults — and an omitted
  CharField with a model default errored "This field is required."

This module owns the translation once, for every scripted surface. The key
insight is that bound forms accept a plain dict of **native Python values**:
``forms.JSONField.to_python`` passes lists/dicts through, ``BooleanField``
handles real booleans, ``DateTimeField`` accepts datetimes. So no stringifying
is needed — just merge instance values / model defaults underneath the incoming
payload and hand the dict to the form.
"""

from __future__ import annotations

import inspect
import json
from typing import Any, Mapping, TypeVar

from django import forms
from django.forms.models import model_to_dict
from django.http import QueryDict

F = TypeVar("F", bound=forms.BaseForm)

def _native(value: Any, form_field: Any = None) -> Any:
    """Normalize one incoming value for bound-form consumption.

    JSONField-destined non-string values are JSON-encoded: empty containers
    (``[]``/``{}``) sit in ``Field.empty_values``, so passed natively they
    collapse to ``None`` in ``to_python`` and violate NOT NULL — the string
    form ``"[]"`` round-trips correctly, and non-empty natives gain nothing
    over it. Model instances collapse to their pk (``model_to_dict`` returns
    instances for M2M); everything else passes through — form fields'
    ``to_python`` handle native lists/dicts/bools/datetimes correctly.
    """
    if isinstance(form_field, forms.JSONField):
        if value is None or isinstance(value, str):
            return value
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return [v.pk if hasattr(v, "pk") else v for v in value]
    return value


def merge_form_payload(
    form_class: type[Any],  # a ModelForm class; base_fields / _meta are metaclass-provided
    incoming: Mapping[str, Any],
    *,
    instance=None,
    instance_fields: list[str] | None = None,
    fill_defaults: bool = False,
) -> dict[str, Any]:
    """Build form data for a scripted create/update from a native payload.

    - ``instance`` (partial update): unspecified fields keep their current
      values, seeded via ``model_to_dict`` limited to ``instance_fields``; a
      form-only field the form lists in ``kept_when_absent`` (a post's
      ``tag_names``, whose blank means "no tags") from what the form shows for
      the row, so leaving it out doesn't clear it.
    - ``fill_defaults`` (create): fields the form knows about that are absent
      from ``incoming`` fall back to the **model field default** when one
      exists — so ``BooleanField(default=True)`` stays True and a CharField
      default satisfies "required" exactly like an ORM ``.create()`` would.
      A form lists in ``unfilled_defaults`` the fields whose absence it must
      see (it picks the value from the rest), which are left out instead.
    - ``incoming`` wins over both. A ``QueryDict`` payload is flattened with
      multi-value keys preserved as lists.
    - A form lists in ``merged_json_fields`` the JSON object fields a partial
      update merges key by key instead of replacing (a dashboard's saved card's
      ``options``): a key left out stays, a key set to ``None`` is removed, and
      the field set to ``None`` clears it. An object sent as a JSON string
      merges the same way. Only with ``instance`` (PATCH, MCP
      ``update_*``); a PUT or a create sends the whole object.
    """
    data: dict[str, Any] = {}
    base_fields = form_class.base_fields

    if instance is not None:
        for key, value in model_to_dict(instance, fields=instance_fields).items():
            data[key] = _native(value, base_fields.get(key))
        # A form-only field whose blank means "clear" (a post's ``tag_names``)
        # keeps, when a partial update leaves it out, what the form shows for
        # the row: it used to arrive blank and clear every tag (G5-1). A form
        # names those in ``kept_when_absent``.
        kept = [n for n in getattr(form_class, "kept_when_absent", ()) if n not in data and n not in incoming]
        if kept:
            shown = build_form(form_class, instance=instance)
            for name in kept:
                initial = shown.get_initial_for_field(shown.fields[name], name)
                if initial is not None:
                    data[name] = _native(initial, base_fields.get(name))

    if fill_defaults:
        model = form_class._meta.model
        unfilled = set(getattr(form_class, "unfilled_defaults", ()))
        for name in base_fields:
            if name in data or name in unfilled:
                continue
            try:
                model_field = model._meta.get_field(name)
            except Exception:
                continue
            if model_field.has_default():
                default = model_field.get_default()
                if default is not None:
                    data[name] = _native(default, base_fields.get(name))

    if isinstance(incoming, QueryDict):
        for key in incoming:
            values = incoming.getlist(key)
            data[key] = values if len(values) > 1 else values[0]
    else:
        for key, value in incoming.items():
            data[key] = _native(value, base_fields.get(key))

    if instance is not None and not isinstance(incoming, QueryDict):
        for name in getattr(form_class, "merged_json_fields", ()):
            sent, stored = incoming.get(name, ...), getattr(instance, name, None)
            if isinstance(sent, str):
                # A JSON object sent as a string (a form-encoded body, a client
                # that stringifies) merges too (G5-4); anything else is left for
                # the form to refuse.
                try:
                    sent = json.loads(sent)
                except ValueError:
                    continue
            if isinstance(sent, dict) and isinstance(stored, dict):
                merged = {**stored, **sent}
                data[name] = _native({k: v for k, v in merged.items() if v is not None}, base_fields.get(name))
            elif name in incoming and sent is None:
                data[name] = _native({}, base_fields.get(name))

    return data


def build_form(form_class: type[F], *args: Any, user: Any = None, **kwargs: Any) -> F:
    """Instantiate *form_class*, passing ``user=`` when the form accepts it.

    ``CRUDView`` builds its HTML forms through ``get_form_kwargs``, which is the
    documented seam a view uses to inject ``request.user`` so the form can scope
    its own ``ModelChoiceField`` querysets (see ``apps/blog/forms.py``). The
    scripted surfaces — REST, MCP, the ``sc`` CLI — do not go through a view and
    historically constructed the form directly, with no user:

        form = form_class(merge_form_payload(form_class, raw))   # no user=

    For a form whose choices are scoped per user that is an **authorization
    hole, not a cosmetic one**, because narrowing a ``ModelChoiceField``'s
    queryset *is* the validation: the field validates the submitted pk against
    its own queryset, so an unscoped queryset accepts any pk in the table. A
    create has no object for ``check_object_permission`` to inspect, and
    ``get_list_queryset`` only scopes reads — so on a create the form is the
    only gate there is, and it was being built disarmed.

    Measured consequence before this existed: any authenticated account could
    ``POST /smallstack/api/blog/posts/`` with another user's ``blog`` id and
    have the row committed into a blog it cannot even read — including a
    private one — and the same through the generated MCP ``create_*`` tools.
    Session auth is accepted on these surfaces and signup is on by default, so
    the floor for that was a self-registered account holding no API token.

    Forms that don't take ``user`` are constructed unchanged, so this is safe to
    use at every scripted call site regardless of the form class. Introspection
    is on the signature rather than a ``try/except TypeError``, because a
    ``TypeError`` raised *inside* a form's own ``__init__`` would otherwise be
    silently swallowed and retried without the user — reopening the hole for
    exactly the forms that care about it.
    """
    if user is not None and _accepts_user(form_class):
        kwargs["user"] = user
    return form_class(*args, **kwargs)


def _accepts_user(form_class: type[Any]) -> bool:
    """Whether *form_class* takes a ``user`` keyword, anywhere in its MRO.

    Checking only ``form_class.__init__`` is not enough, and getting this wrong
    fails **open**. The shipped pattern is a base that declares the keyword and
    subclasses that override ``__init__`` for unrelated reasons::

        class _UserScopedForm(forms.ModelForm):
            def __init__(self, *args, user=None, **kwargs):   # declares it
                ...

        class PostForm(_UserScopedForm):
            def __init__(self, *args, **kwargs):              # hides it
                super().__init__(*args, **kwargs)

    ``inspect.signature(PostForm.__init__)`` shows no ``user``, so a direct
    check skips the user and leaves the queryset unscoped — which is the whole
    vulnerability. Three of ``apps/blog``'s four scoped forms have exactly this
    shape (``PostForm``, ``BlogForm``, ``TagForm``); only ``IssueForm`` declares
    nothing and inherits the base signature. The first version of this helper
    checked ``__init__`` alone and consequently fixed one form in four — caught
    by the integration harness re-running its cross-tenant probe, not by the
    unit tests, whose fixture form declared ``user=`` directly.

    So: walk the MRO and accept if **any** ``__init__`` declares ``user``
    explicitly. A VAR_KEYWORD is still not treated as consent on its own —
    plain ModelForms declare ``(*args, **kwargs)`` and forward to
    ``ModelForm.__init__``, which has no ``user`` argument, so that would raise
    TypeError on most forms in the codebase. The combination (a declaring base +
    kwargs-forwarding subclasses) is what works, and it is the pattern in use.
    """
    # `__dict__`, not getattr: a cached answer on a *base* class must not be
    # inherited by a subclass that hides the parameter — that would make the
    # verdict depend on which class happened to be probed first.
    cached = form_class.__dict__.get("_accepts_user_kwarg")
    if cached is not None:
        return bool(cached)

    accepts = False
    for klass in getattr(form_class, "__mro__", (form_class,)):
        init = klass.__dict__.get("__init__")
        if init is None:
            continue
        try:
            params = inspect.signature(init).parameters
        except (TypeError, ValueError):  # pragma: no cover - exotic callables
            continue
        if any(
            name == "user"
            and p.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            for name, p in params.items()
        ):
            accepts = True
            break

    try:
        form_class._accepts_user_kwarg = accepts
    except Exception:  # pragma: no cover - immutable class
        pass
    return accepts
