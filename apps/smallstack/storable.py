"""Every write to a framework model is checked against what the database can store.

A form refuses a value longer than its field and a NUL character, but many
writes skip a form: service functions (``create_group``, ``set_post_tags``,
``request_approval``), runbook and MCP document writes, JSON fields, the
``sc`` CLI. On SQLite those values were stored; on Postgres the INSERT raised
``DataError`` and the request answered 500, or MCP ``-32603`` naming the
database error (evaluation 56, P1-4, P1-5). Display names took control and
bidirectional characters on every path but the few that checked (P1-16).

So the rules are applied once, on save, to every model of a framework app (and
``auth.Group``, which the access app writes):

- :func:`unstorable_problems`: a ``CharField`` value longer than its
  ``max_length``, or a NUL in any text or JSON value, is refused with a
  ``ValidationError`` naming the field, on every engine;
- a display name (a ``name``, ``title``, ``display_name`` or ``label``
  ``CharField``) holding a control or invisible format character
  (:func:`~apps.smallstack.logging.has_control_or_format_chars`) is stored
  cleaned (:func:`~apps.smallstack.logging.clean_display_text`): the bidi
  override that makes ``p1‮gnp.exe`` read as ``p1exe.png`` is dropped. Clean,
  not refuse, so a row already holding one can still be saved by a job that
  changes another field.

:class:`UnstorableValueMiddleware` answers a ``ValidationError`` or
``DataError`` that reaches the top of a request with a 400 (the error envelope
for an API caller, the 400 page otherwise), never a 500 carrying the
database's message. The MCP dispatcher does the same for a tool.

A project's own models aren't checked by default; call
:func:`check_storable` from a model's ``save()`` (or connect
:func:`check_storable_on_save` to its ``pre_save``) to opt one in.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from django.core.exceptions import ValidationError
from django.db import models
from django.http import HttpRequest, HttpResponse

logger = logging.getLogger(__name__)

#: ``CharField`` names shown to people as a name: cleaned of control and
#: invisible format characters on save.
DISPLAY_NAME_FIELDS = frozenset({"name", "title", "display_name", "label"})

#: Models outside the framework apps that the framework writes.
EXTRA_CHECKED_MODELS = frozenset({"auth.group"})


def _is_framework_model(model: type[models.Model]) -> bool:
    from .template_hygiene import FRAMEWORK_APPS

    if model._meta.label_lower in EXTRA_CHECKED_MODELS:
        return True
    parts = (model.__module__ or "").split(".")
    return len(parts) > 2 and parts[0] == "apps" and parts[1] in FRAMEWORK_APPS


def unstorable_problems(instance: models.Model) -> dict[str, list[str]]:
    """``{field name: [message]}`` for each value of *instance* the database
    can't store: longer than the column, or holding a NUL."""
    from .nul_guard import find_nul

    problems: dict[str, list[str]] = {}
    for field in instance._meta.concrete_fields:
        if not isinstance(field, (models.CharField, models.TextField, models.JSONField)):
            continue
        value = getattr(instance, field.attname, None)
        if value is None:
            continue
        if isinstance(field, models.JSONField):
            if find_nul(value) is not None:
                problems[field.name] = ["Null characters are not allowed."]
            continue
        if not isinstance(value, str):
            continue
        if "\x00" in value:
            problems[field.name] = ["Null characters are not allowed."]
        elif isinstance(field, models.CharField) and field.max_length and len(value) > field.max_length:
            problems[field.name] = [
                f"Ensure this value has at most {field.max_length} characters (it has {len(value)})."
            ]
    return problems


def clean_display_names(instance: models.Model) -> None:
    """Clean each display-name field of *instance* that holds a control or
    invisible format character (:data:`DISPLAY_NAME_FIELDS`)."""
    from .logging import clean_display_text, has_control_or_format_chars

    for field in instance._meta.concrete_fields:
        if field.name not in DISPLAY_NAME_FIELDS or not isinstance(field, models.CharField):
            continue
        value = getattr(instance, field.attname, None)
        if isinstance(value, str) and has_control_or_format_chars(value):
            setattr(instance, field.attname, clean_display_text(value, field.max_length or len(value)))


def check_storable(instance: models.Model) -> None:
    """Raise ``ValidationError`` for a value the database can't store (a NUL is
    refused, even in a display name), then clean *instance*'s display names
    (see the module doc)."""
    problems = unstorable_problems(instance)
    if problems:
        raise ValidationError(problems)
    clean_display_names(instance)


def check_storable_on_save(
    sender: type[models.Model], instance: models.Model, raw: bool = False, **kwargs: Any
) -> None:
    """``pre_save`` receiver: :func:`check_storable` for a framework model
    (fixtures loaded raw are left alone)."""
    if raw or not _is_framework_model(sender):
        return
    check_storable(instance)


def connect() -> None:
    from django.db.models.signals import pre_save

    pre_save.connect(check_storable_on_save, dispatch_uid="smallstack.storable.check_storable_on_save")


class UnstorableValueMiddleware:
    """A ``ValidationError`` or ``DataError`` that reaches the top of a request
    is the caller's value, not a server fault: 400, with the field messages of
    a ``ValidationError`` and never the database's text. A unique-constraint
    ``IntegrityError`` is a 409 (a race, or a cleaned name that collides)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        from django.db import DataError

        if isinstance(exception, ValidationError):
            if hasattr(exception, "error_dict"):
                errors: dict[str, list[str]] = {k: list(v) for k, v in exception.message_dict.items()}
            else:
                errors = {"__all__": list(exception.messages)}
            logger.warning("Refused an unstorable value: %s %s fields=%s", request.method, request.path, sorted(errors))
        elif isinstance(exception, DataError):
            logger.warning("The database refused a value: %s %s", request.method, request.path, exc_info=exception)
            errors = {"__all__": ["A value was refused by the database (too long, or a character it can't store)."]}
        elif _is_unique_violation(exception):
            # Two writes raced for one unique value, or a display name cleaned
            # on save (above) became one a row already has: a conflict, 409.
            logger.warning("A write met a unique constraint: %s %s", request.method, request.path, exc_info=exception)
            errors = {"__all__": ["A value must be unique, and another row already has it."]}
            return _answer(request, errors, 409)
        else:
            return None
        return _answer(request, errors, 400)


def _is_unique_violation(exception: Exception) -> bool:
    from django.db import IntegrityError

    if not isinstance(exception, IntegrityError):
        return False
    cause = exception.__cause__
    if getattr(cause, "sqlstate", None) == "23505" or getattr(cause, "pgcode", None) == "23505":
        return True  # Postgres unique_violation
    return "UNIQUE constraint failed" in str(exception)  # SQLite


def _answer(request: HttpRequest, errors: dict[str, list[str]], status: int) -> HttpResponse:
    from .nul_guard import _wants_api_answer

    match = getattr(request, "resolver_match", None)
    if _wants_api_answer(request, match.func if match else None):
        from django.http import JsonResponse

        from .error_envelope import envelope

        return JsonResponse(envelope({"errors": errors}, status), status=status)
    from django.core.exceptions import BadRequest
    from django.urls import get_resolver

    message = "; ".join(m for messages in errors.values() for m in messages)
    if status != 400:
        from django.http import HttpResponse as PlainResponse

        return PlainResponse(message, status=status, content_type="text/plain; charset=utf-8")
    handler: Any = get_resolver(getattr(request, "urlconf", None)).resolve_error_handler(400)
    response: HttpResponse = handler(request, BadRequest(message))
    return response
