"""API rate limits: how many requests a minute an API token may make.

An agent in a loop, or a script with a bug, can call the API as fast as the
server answers. Each API token gets a budget a minute, counted separately for
reads (``GET``/``HEAD``, read-only MCP tools) and writes (everything else, write
MCP tools); a staff account's tokens get ``staff_multiplier`` times both. A call
over the budget is refused before it runs: REST answers ``429`` with
``Retry-After``, MCP refuses with the ``rate_limited`` code. Browser sessions
aren't limited: the site's own pages are not the risk, and a busy dashboard
makes dozens of calls a minute.

Where the numbers come from, first match wins:

1. the token's own ``rate_limit`` (one number for reads and writes; 0 = none),
   set on its page or with ``sc token limit``;
2. the site's limits as edited at ``/smallstack/api/limits/``
   (:class:`~apps.smallstack.models.RateLimitPolicy`);
3. ``SMALLSTACK_API_RATE_LIMITS`` in settings, the shipped defaults.

``enabled: False`` (on the page or in settings) turns every limit off.

The counts live in :class:`~apps.smallstack.models.RateLimitWindow`, one row a
token a minute, bumped with an atomic ``UPDATE``: every server process shares
them, on SQLite or Postgres, with no cache server. Fixed one-minute windows: a
caller can spend a budget at the end of one minute and again at the start of
the next, which is fine for stopping a runaway loop.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Sum

#: The defaults when settings don't say (and what settings ship).
BUILT_IN = {"enabled": True, "read_per_minute": 120, "write_per_minute": 30, "staff_multiplier": 2}

#: How long a process keeps the site's limits before reading them again, so an
#: edit on the Limits page reaches every server process within this many seconds.
POLICY_TTL = 10.0

#: Minutes of counts a token keeps (the Limits page reads the last hour).
KEEP_MINUTES = 24 * 60


@dataclass(frozen=True)
class Limits:
    enabled: bool
    read_per_minute: int
    write_per_minute: int
    staff_multiplier: int
    #: "settings" (the shipped defaults) or "page" (edited on the Limits page).
    source: str = "settings"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    #: The limit applied, 0 when none.
    limit: int = 0
    remaining: int = 0
    #: Unix time the current minute ends.
    reset_at: int = 0
    retry_after: int = 0
    write: bool = False

    @property
    def message(self) -> str:
        kind = "writes" if self.write else "reads"
        return (
            f"Rate limit reached: this token may make {self.limit} {kind} a minute. "
            f"Try again in {self.retry_after} second{'' if self.retry_after == 1 else 's'}."
        )


ALLOW = Decision(allowed=True)

#: Changing the site's limits or a token's own (superusers always may).
CHANGE_PERMISSION = "smallstack.change_ratelimitpolicy"


def may_change(user: Any) -> bool:
    """Whether ``user`` may change the site's limits or a token's own."""
    return bool(user and user.is_active and (user.is_superuser or user.has_perm(CHANGE_PERMISSION)))


def describe(token: Any) -> str:
    """``token``'s limits in words, for its page and ``sc``."""
    limits = current()
    if not limits.enabled:
        return "No limit (API rate limits are off)"
    if token.rate_limit is not None:
        return f"{token.rate_limit} a minute, reads and writes (its own)" if token.rate_limit else "No limit (its own)"
    reads, writes = limit_for(token, write=False, limits=limits), limit_for(token, write=True, limits=limits)
    return f"{reads or 'any'} reads, {writes or 'any'} writes a minute (the site's)"


def defaults() -> Limits:
    """The limits settings give (``SMALLSTACK_API_RATE_LIMITS`` over the built-in ones)."""
    raw = {**BUILT_IN, **(getattr(settings, "SMALLSTACK_API_RATE_LIMITS", None) or {})}
    return Limits(
        enabled=bool(raw["enabled"]),
        read_per_minute=int(raw["read_per_minute"]),
        write_per_minute=int(raw["write_per_minute"]),
        staff_multiplier=max(1, int(raw["staff_multiplier"])),
    )


_cached: tuple[float, Limits] | None = None


def current() -> Limits:
    """The site's limits now: the Limits page's, else the defaults."""
    global _cached
    now = time.monotonic()
    if _cached is not None and _cached[0] > now:
        return _cached[1]
    from .models import RateLimitPolicy

    row = RateLimitPolicy.objects.order_by("pk").first()
    if row is None:
        limits = defaults()
    else:
        limits = Limits(
            enabled=row.enabled,
            read_per_minute=row.read_per_minute,
            write_per_minute=row.write_per_minute,
            staff_multiplier=max(1, row.staff_multiplier),
            source="page",
        )
    _cached = (now + POLICY_TTL, limits)
    return limits


def invalidate() -> None:
    """Forget this process's copy of the site's limits (after an edit)."""
    global _cached
    _cached = None


def limit_for(token: Any, *, write: bool, limits: Limits | None = None) -> int:
    """Requests a minute ``token`` may make of this kind; 0 for no limit."""
    limits = limits or current()
    if not limits.enabled:
        return 0
    own = getattr(token, "rate_limit", None)
    if own is not None:
        return int(own)
    base = limits.write_per_minute if write else limits.read_per_minute
    if base and getattr(getattr(token, "user", None), "is_staff", False):
        base *= limits.staff_multiplier
    return base


def key_for(token: Any, *, write: bool) -> str:
    return f"token:{token.pk}:{'write' if write else 'read'}"


def _bump(key: str, window: int) -> int:
    """Add one to ``key``'s count this minute and return it."""
    from .models import RateLimitWindow

    rows = RateLimitWindow.objects.filter(key=key, window=window)
    if not rows.update(count=F("count") + 1):
        try:
            with transaction.atomic():  # a savepoint: on Postgres a failed INSERT must not poison the request
                RateLimitWindow.objects.create(key=key, window=window, count=1)
        except IntegrityError:  # another process started this minute first
            rows.update(count=F("count") + 1)
        else:
            RateLimitWindow.objects.filter(key=key, window__lt=window - KEEP_MINUTES).delete()
            return 1
    return int(rows.values_list("count", flat=True).first() or 1)


#: Where a request keeps the decision for its own call (see :func:`add_headers`).
REQUEST_ATTR = "_rate_limit_decision"


def remember(request: Any, decision: Decision) -> None:
    """Keep ``decision`` on ``request`` for :func:`add_headers`."""
    if request is not None:
        setattr(request, REQUEST_ATTR, decision)


def add_headers(request: Any, response: Any) -> None:
    """``X-RateLimit-Limit`` / ``-Remaining`` / ``-Reset`` on the answer to a
    limited token's call, a success as well as the ``429``, so a client can pace
    itself before it's refused. Called by ``RequestIDMiddleware`` for every
    response; nothing for a call no limit applied to (a session, an exempt token)."""
    decision = getattr(request, REQUEST_ATTR, None)
    if decision is None or not decision.limit:
        return
    response.setdefault("X-RateLimit-Limit", str(decision.limit))
    response.setdefault("X-RateLimit-Remaining", str(decision.remaining))
    response.setdefault("X-RateLimit-Reset", str(decision.reset_at))


def hit(token: Any, *, write: bool, now: float | None = None) -> Decision:
    """Count one call by ``token`` and say whether it may go ahead.

    The refused call is counted too (in ``rejected``), so the Limits page shows
    who is being held back."""
    limit = limit_for(token, write=write)
    if not limit or token is None or getattr(token, "pk", None) is None:
        return ALLOW
    now = time.time() if now is None else now
    window = int(now // 60)
    key = key_for(token, write=write)
    count = _bump(key, window)
    reset_at = (window + 1) * 60
    retry_after = max(1, math.ceil(reset_at - now))
    if count > limit:
        from .models import RateLimitWindow

        RateLimitWindow.objects.filter(key=key, window=window).update(rejected=F("rejected") + 1)
        return Decision(False, limit, 0, reset_at, retry_after, write)
    return Decision(True, limit, limit - count, reset_at, retry_after, write)


def usage(*, minutes: int = 60, now: float | None = None) -> list[dict[str, Any]]:
    """Per token over the last ``minutes``: reads, writes and refusals, busiest first."""
    from .models import APIToken, RateLimitWindow

    now = time.time() if now is None else now
    since = int(now // 60) - minutes + 1
    totals: dict[int, dict[str, Any]] = {}
    rows = (
        RateLimitWindow.objects.filter(window__gte=since, key__startswith="token:")
        .values("key")
        .annotate(n=Sum("count"), refused=Sum("rejected"))
    )
    for row in rows:
        _, token_pk, kind = str(row["key"]).split(":", 2)
        entry = totals.setdefault(int(token_pk), {"reads": 0, "writes": 0, "refused": 0})
        entry["writes" if kind == "write" else "reads"] += row["n"] or 0
        entry["refused"] += row["refused"] or 0
    tokens = APIToken.objects.select_related("user").in_bulk(list(totals))
    out = []
    for pk, entry in totals.items():
        token = tokens.get(pk)
        if token is None:
            continue
        out.append(
            {
                "token": token,
                **entry,
                "read_limit": limit_for(token, write=False),
                "write_limit": limit_for(token, write=True),
            }
        )
    out.sort(key=lambda e: (e["refused"], e["reads"] + e["writes"]), reverse=True)
    return out
