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
# The scopes lookups may see just now (see :func:`seen_by`); None = every scope.
_seen: ContextVar["frozenset[str] | None"] = ContextVar("smallstack_seen_scopes", default=None)
_UNSET: Any = object()
# Who is writing just now (see :func:`writing_as`); _UNSET = the request's user.
_writer: ContextVar[Any] = ContextVar("smallstack_scope_writer", default=_UNSET)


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


def looks_missing(scope: str) -> bool:
    """Whether a row (or dataset) in *scope* should read as missing just now:
    its scope is being hidden (:func:`hiding`), or lookups are limited to what
    someone may see (:func:`seen_by`) and it isn't among them."""
    if not scope:
        return False
    if scope in _hidden.get():
        return True
    seen = _seen.get()
    return seen is not None and scope not in seen


def lookup_q() -> Q | None:
    """The filter lookups apply just now (:func:`hiding`, :func:`seen_by`), or
    None when every row is in view."""
    hidden, seen = _hidden.get(), _seen.get()
    if not hidden and seen is None:
        return None
    q = Q()
    if hidden:
        q &= ~Q(scope__in=hidden)
    if seen is not None:
        q &= Q(scope="") | Q(scope__in=seen)
    return q


@contextmanager
def seen_by(user: Any) -> Iterator[None]:
    """Look things up as *user* sees them: rows and datasets in a scope they
    may not see read as missing in the block, exactly as a key that doesn't
    exist. For checks that run before (or instead of) a write's validation: a
    preview, or a "can you read this card's data" test, so the answer for
    another scope's key is the answer for a missing one, word for word."""
    allowed = scopes_for(user) if user is not None else None
    outer = _seen.get()
    if allowed is not None and outer is not None:
        allowed = allowed & outer
    token = _seen.set(allowed if allowed is not None else outer)
    try:
        yield
    finally:
        _seen.reset(token)


@contextmanager
def writing_as(user: Any) -> Iterator[None]:
    """Validate the writes in the block as *user*'s: what they may not see
    reads as missing, and a scope is only adopted from what they can see.
    ``None`` validates each row as its own maker's (a cascade the system makes,
    not the person whose edit set it off). Outside any block the writer is
    the signed-in user of the current request (the API token's owner on REST
    and MCP), else the row's owner or maker."""
    token = _writer.set(user)
    try:
        yield
    finally:
        _writer.reset(token)


def bind_writer(user: Any) -> Any:
    """:func:`writing_as` without a block, for a dispatcher that sets and
    resets its own context: returns a token for :func:`unbind_writer`."""
    return _writer.set(user)


def unbind_writer(token: Any) -> None:
    _writer.reset(token)


def current_writer(default: Any = None) -> Any:
    """Who a write is validated as (see :func:`writing_as`); *default* (the
    row's owner or maker) when nobody is."""
    writer = _writer.get()
    if writer is _UNSET:
        try:
            from apps.access.context import current_actor
        except ImportError:  # pragma: no cover -- a project without apps.access
            return default
        writer = current_actor()
    return default if writer is None else writer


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
