"""Scopes: rows that belong to one group of people (a customer, say).

A blank scope is everyone's, as before. A project that uses scopes says who may
see which with ``set_scope_policy``; without a policy nothing changes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from django.db.models import Q

logger = logging.getLogger(__name__)

# The scopes a user may see, or None for every scope.
ScopePolicy = Callable[[Any], "frozenset[str] | None"]

_policy: ScopePolicy | None = None
_current: ContextVar[str] = ContextVar("smallstack_scope", default="")
_hidden: ContextVar[frozenset[str]] = ContextVar("smallstack_hidden_scopes", default=frozenset())


def set_scope_policy(policy: ScopePolicy | None) -> None:
    global _policy
    _policy = policy


def scopes_for(user: Any) -> frozenset[str] | None:
    if _policy is None:
        return None
    try:
        return _policy(user)
    except Exception:  # noqa: BLE001 -- a broken policy opens nothing
        logger.exception("scope policy raised; refusing every scope")
        return frozenset()


def may_see_scope(user: Any, scope: str) -> bool:
    allowed = scopes_for(user)
    return not scope or allowed is None or scope in allowed


def scope_q(user: Any) -> Q:
    allowed = scopes_for(user)
    return Q() if allowed is None else Q(scope="") | Q(scope__in=allowed)


def only_scope(user: Any) -> str:
    """The scope of someone who belongs to exactly one, else blank."""
    allowed = scopes_for(user) if user is not None else None
    return next(iter(allowed)) if allowed and len(allowed) == 1 else ""


def current_scope() -> str:
    """The scope new rows get: the customer being worked on."""
    return _current.get()


@contextmanager
def working_in(scope: str) -> Iterator[None]:
    token = _current.set(scope)
    try:
        yield
    finally:
        _current.reset(token)


def hidden_scopes() -> frozenset[str]:
    """Scopes whose rows lookups skip just now (see :func:`hiding`)."""
    return _hidden.get()


@contextmanager
def hiding(scopes: frozenset[str]) -> Iterator[None]:
    """Make rows (and datasets) in *scopes* look missing while validating a
    write by someone who may not see them. "No metric with key 'x'" then reads
    the same whether 'x' doesn't exist or is another scope's, so a refusal
    never tells someone what another scope has."""
    token = _hidden.set(_hidden.get() | scopes)
    try:
        yield
    finally:
        _hidden.reset(token)
