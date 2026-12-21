"""Approval services — transport-agnostic; Web, REST, MCP, and the CLI all
call these functions, so behavior is identical everywhere (runbook service
convention).

``status`` / ``decided_*`` are written ONLY here. Every terminal transition
uses the same race-safe conditional UPDATE (the scheduler tick's claim
pattern): exactly one of two simultaneous decisions wins; the loser gets a
clean ``NotPending``.

The kind callback runs post-claim and NEVER breaks the decision — a failure
lands in ``callback_error`` for the console to surface.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, NoReturn, Sequence

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from apps.smallstack.audit import ADDITION, CHANGE, log_system_write, log_write
from apps.smallstack.exceptions import FeatureDisabled

from . import permissions
from .models import ApprovalRequest, summarize_error
from .registry import get_kind, resolve_on_decision
from .signals import approval_decided, approval_requested

logger = logging.getLogger(__name__)

Actor = permissions.Actor


class ApprovalError(Exception):
    """Base for approval failures."""


class NotEligible(ApprovalError):
    """The actor may not perform this transition (→ 403 on HTTP surfaces)."""


class NotPending(ApprovalError):
    """The request is already decided/canceled/expired (→ 409 on REST)."""


class TargetChanged(NotPending):
    """Someone approved after the target changed or was deleted: the request
    is now ``stale`` and nothing was applied (→ 409 on REST, ``conflict`` on
    MCP). File a new request for the target as it is now."""


class UnknownKind(ApprovalError):
    """Filing with a kind no app registered (→ 400 on HTTP surfaces)."""


class ApprovalRefused(NotEligible):
    """The kind's ``check_approve`` refused this approver: approving would
    change nothing. The request stays pending (→ 403, with the reason)."""


class NotRemotelyFileable(NotEligible):
    """The kind declares ``remote_filing=False``: only its own app's code may
    file it, so the generic REST/MCP filing surfaces refuse (→ 403)."""


class TooManyPending(ApprovalError):
    """The requester already has the maximum pending requests for this kind
    (→ 429 on REST/MCP). The abuse model is an agent token in a loop: without a
    cap one identity can bury every approver's bell and mailbox, which defeats
    the gate by fatigue rather than by a bug."""


class ApprovalsDisabled(ApprovalError, FeatureDisabled):
    """SMALLSTACK_APPROVALS_ENABLED is off — the app is dark (→ 503).

    Also a :class:`~apps.smallstack.exceptions.FeatureDisabled`, so **any**
    ``@api_view`` endpoint that calls into approvals degrades to a 503 with the
    standard envelope instead of a 500. Approvals' own routes are unmounted when
    the switch is off, so this is the only way the 503 is ever observable.
    """


def enabled() -> bool:
    """The master switch. When off, the URLs are not mounted (see
    ``apps/smallstack/site_urls.py``), the sweep job is not registered, and
    every state-changing service call raises :class:`ApprovalsDisabled` rather
    than half-working with the fan-out silently dead."""
    return bool(getattr(settings, "SMALLSTACK_APPROVALS_ENABLED", True))


def _require_enabled() -> None:
    if not enabled():
        raise ApprovalsDisabled(
            "Approvals is disabled (SMALLSTACK_APPROVALS_ENABLED=False): no "
            "request can be filed or decided, and nothing would be notified."
        )


def _check_pending_cap(*, kind: str, actor: Actor) -> None:
    cap = int(getattr(settings, "SMALLSTACK_APPROVALS_MAX_PENDING_PER_REQUESTER", 50))
    actor_pk = getattr(actor, "pk", None)
    if cap <= 0 or actor_pk is None:  # 0 = no cap
        return
    outstanding = ApprovalRequest.objects.actionable().filter(
        requested_by_id=actor_pk, kind=kind
    ).count()
    if outstanding >= cap:
        raise TooManyPending(
            f"You already have {outstanding} pending {kind!r} requests "
            f"(limit {cap}). Wait for them to be decided or raise "
            "SMALLSTACK_APPROVALS_MAX_PENDING_PER_REQUESTER."
        )


def request_approval(
    *,
    kind: str,
    title: str,
    actor: Actor,
    description: str = "",
    context: dict[str, Any] | None = None,
    target: models.Model | None = None,
    assignees: Sequence[Any] | None = None,
    expires_at: datetime | None = None,
    expires_in: timedelta | None = None,
    require_known_kind: bool = False,
    remote: bool = False,
    source: str = "web",
) -> ApprovalRequest:
    """File a new approval request.

    Expiry precedence: explicit ``expires_at`` → ``expires_in`` → the kind's
    ``default_expires_in`` → SMALLSTACK_APPROVALS_DEFAULT_EXPIRES_MINUTES
    (0 = never). Unregistered kinds are allowed by default (rows must outlive
    code churn); pass ``require_known_kind=True`` on surfaces where a typo is
    likelier than a plan (REST/MCP do).

    ``remote=True`` marks the generic filing surfaces (the REST create endpoint
    and the MCP ``request_approval`` tool): a kind registered with
    ``remote_filing=False`` is refused there with :class:`NotRemotelyFileable`.
    """
    _require_enabled()
    _check_pending_cap(kind=kind, actor=actor)
    kind_def = get_kind(kind)
    if require_known_kind and kind_def is None:
        from .registry import known_keys

        known = ", ".join(known_keys()) or "(none registered)"
        raise UnknownKind(f"Unknown approval kind {kind!r}. Known kinds: {known}")
    if remote and kind_def is not None and not kind_def.remote_filing:
        raise NotRemotelyFileable(
            f"Approval kind {kind!r} can only be filed by its own app's tool, not through the generic filing endpoint."
        )

    if expires_at is None:
        if expires_in is None and kind_def is not None:
            expires_in = kind_def.default_expires_in
        if expires_in is None:
            default_minutes = int(
                getattr(settings, "SMALLSTACK_APPROVALS_DEFAULT_EXPIRES_MINUTES", 0)
            )
            if default_minutes > 0:
                expires_in = timedelta(minutes=default_minutes)
        if expires_in is not None:
            expires_at = timezone.now() + expires_in

    req = ApprovalRequest(
        kind=kind,
        title=title[:200],
        description=description,
        context=context or {},
        requested_by=actor if getattr(actor, "pk", None) is not None else None,
        expires_at=expires_at,
    )
    req.set_target(target)
    if target is not None and getattr(target, "pk", None) is not None:
        # The stored row, not the caller's instance: unsaved edits on it aren't
        # what an approver will see, or what the callback will act on.
        from .fingerprint import fingerprint

        req.target_fingerprint = fingerprint(kind, req.target)
    req.save()
    if assignees:
        req.assignees.set([u for u in assignees if getattr(u, "pk", None) is not None])

    log_write(actor, req, ADDITION, source)
    transaction.on_commit(
        lambda: approval_requested.send(
            sender=ApprovalRequest, request=req, actor=actor
        )
    )
    return req


def _claim(req: ApprovalRequest, **fields: Any) -> None:
    """Atomically transition a PENDING row; raise NotPending if we lost."""
    updated = ApprovalRequest.objects.filter(
        pk=req.pk, status=ApprovalRequest.Status.PENDING
    ).update(**fields)
    if not updated:
        req.refresh_from_db()
        raise NotPending(f"This request is already {req.get_status_display().lower()}.")
    req.refresh_from_db()


def _run_callback(req: ApprovalRequest) -> None:
    """Run the kind's on_decision callback; never raises. A failure is stored
    in callback_error so the console can surface it."""
    callback = resolve_on_decision(get_kind(req.kind))
    if callback is None:
        return
    try:
        # A savepoint: a callback whose query fails rolls back its own writes
        # only, and the error can still be stored (decide runs it in a transaction).
        with transaction.atomic():
            callback(req)
    except Exception as exc:  # noqa: BLE001 — the decision stands regardless
        # The traceback goes to the log; the row (shown on the request page and
        # returned to the requester by REST and MCP) gets one line, never the
        # frames and server paths.
        logger.exception("approvals: on_decision failed for %s (%s)", req.pk, req.kind)
        ApprovalRequest.objects.filter(pk=req.pk).update(callback_error=_one_line(exc))
        req.refresh_from_db()


def _one_line(exc: BaseException) -> str:
    message = summarize_error(str(exc))
    return f"{type(exc).__name__}: {message}"[:500] if message else type(exc).__name__


def _finish(req: ApprovalRequest, *, actor: Actor, source: str) -> ApprovalRequest:
    _run_callback(req)
    # The claim wrote via queryset .update(), which fires no post_save — but a
    # terminal transition is exactly the event outside observers exist for
    # (webhooks emit `<label>.approvalrequest.updated`, search reindexes).
    # Re-save the claimed fields so every post_save tap sees it; the race was
    # already settled by the conditional UPDATE, so this is single-winner code.
    req.save(
        update_fields=[
            "status",
            "decided_by",
            "decided_at",
            "decision_note",
            "callback_error",
            "updated_at",
        ]
    )
    if getattr(actor, "pk", None) is None:
        # Expiry has no human actor; without this the one terminal outcome
        # nobody caused was also the one with no audit row.
        log_system_write(req, CHANGE, source)
    else:
        log_write(actor, req, CHANGE, source)
    transaction.on_commit(
        lambda: approval_decided.send(
            sender=ApprovalRequest, request=req, actor=actor, source=source
        )
    )
    return req


def decide(
    req: ApprovalRequest,
    *,
    actor: Actor,
    approved: bool,
    note: str = "",
    source: str = "web",
) -> ApprovalRequest:
    """Approve or reject a pending request (eligibility enforced here)."""
    _require_enabled()
    if req.is_overdue:
        # Lazily expire rather than letting a decision land on a dead request.
        _claim(req, status=ApprovalRequest.Status.EXPIRED, decided_at=timezone.now())
        _finish(req, actor=None, source="expiry")
        raise NotPending("This request expired before it was decided.")

    if not req.is_pending:
        # Ordering matters for the error a caller sees: "already approved" is
        # actionable; "not eligible" on a decided row would be misleading.
        raise NotPending(f"This request is already {req.get_status_display().lower()}.")
    refusal = permissions.decide_refusal(actor, req)
    if refusal:
        raise NotEligible(refusal)
    if not approved:
        _claim(
            req,
            status=ApprovalRequest.Status.REJECTED,
            decided_by=actor,
            decided_at=timezone.now(),
            decision_note=note,
        )
        return _finish(req, actor=actor, source=source)

    from .fingerprint import target_change

    # The target is checked and the approval applied in one transaction, with
    # the target's row locked from the check until the callback has run: a save
    # of the target in between waits, so what is applied is what was checked
    # (T3-6). A stale target is recorded after the transaction, not rolled back.
    with transaction.atomic():
        _lock_target(req)
        change = target_change(req)
        if not change:
            refusal = _approve_refusal(actor, req)
            if refusal:
                raise ApprovalRefused(refusal)
            _claim(
                req,
                status=ApprovalRequest.Status.APPROVED,
                decided_by=actor,
                decided_at=timezone.now(),
                decision_note=note,
            )
            return _finish(req, actor=actor, source=source)
    _refuse_stale(req, change)


def _lock_target(req: ApprovalRequest) -> None:
    """Lock ``req``'s target row for the rest of the transaction (Postgres
    ``SELECT … FOR UPDATE``; SQLite's IMMEDIATE transaction already holds the
    write lock). Nothing to lock without a target or a recorded fingerprint."""
    ct = req.target_content_type
    model = ct.model_class() if ct is not None else None
    if model is None or not req.target_object_id or not req.target_fingerprint:
        return
    try:
        list(model._base_manager.select_for_update().filter(pk=req.target_object_id).values_list("pk"))
    except (ValueError, TypeError):  # a pk this model can't take: target_change finds it gone
        return


def _refuse_stale(req: ApprovalRequest, change: str) -> NoReturn:
    """Make ``req`` stale and raise :class:`TargetChanged` (its target changed,
    or vanished, since it was filed).

    Stale is terminal, like expiry: the approver didn't decide anything, so it
    is recorded with no actor, and the reason is the request's note."""
    from .fingerprint import change_message

    message = change_message(req, change)
    _claim(req, status=ApprovalRequest.Status.STALE, decided_at=timezone.now(), decision_note=message)
    _finish(req, actor=None, source="stale")
    raise TargetChanged(message)


def _approve_refusal(actor: Actor, req: ApprovalRequest) -> str:
    """The kind's ``check_approve`` reason for refusing ``actor``'s approval,
    or "". A hook that raises refuses too (with its one-line message): an
    approval whose effect can't be checked is not recorded as approved."""
    kind = get_kind(req.kind)
    hook = getattr(kind, "check_approve", None)
    if hook is None:
        return ""
    try:
        return str(hook(actor, req) or "")
    except Exception as exc:  # noqa: BLE001 — refuse rather than approve blind
        logger.exception("approvals: check_approve failed for %s (%s)", req.pk, req.kind)
        return _one_line(exc)


def approve(req: ApprovalRequest, *, actor: Actor, note: str = "", source: str = "web") -> ApprovalRequest:
    return decide(req, actor=actor, approved=True, note=note, source=source)


def reject(req: ApprovalRequest, *, actor: Actor, note: str = "", source: str = "web") -> ApprovalRequest:
    return decide(req, actor=actor, approved=False, note=note, source=source)


def cancel(
    req: ApprovalRequest, *, actor: Actor, note: str = "", source: str = "web"
) -> ApprovalRequest:
    """Withdraw a pending request (requester or staff)."""
    _require_enabled()
    if not permissions.can_cancel(actor, req):
        kind = get_kind(req.kind)
        narrowed = kind is not None and kind.can_cancel is not None and req.is_pending and permissions.is_staff(actor)
        if narrowed:
            raise NotEligible(
                "This kind of request can be canceled only by its requester or someone who could decide it."
            )
        raise NotEligible("Only the requester or staff can cancel this request.")
    _claim(
        req,
        status=ApprovalRequest.Status.CANCELED,
        decided_by=actor,
        decided_at=timezone.now(),
        decision_note=note,
    )
    return _finish(req, actor=actor, source=source)


def lazy_expire_limit() -> int:
    """How many overdue rows an interactive page-load may expire itself.

    Expiring a row is not free: it runs the kind callback, re-saves, audits,
    fires ``approval_decided``, writes in-app notifications, queues an email and
    fans out a webhook delivery — roughly 20 queries per row. Unbounded, the
    first visitor after a backlog paid the whole bill inside their GET
    (200 overdue rows = 4,017 queries / 0.57 s; 1,000 rows = 2.8 s). Bounded, the
    page stays responsive and the scheduled sweep drains the remainder.
    """
    return int(getattr(settings, "SMALLSTACK_APPROVALS_LAZY_EXPIRE_LIMIT", 25))


def mark_expired(qs: models.QuerySet | None = None, *, limit: int | None = None) -> int:
    """Expire overdue pending requests. Race-safe per row; the kind callback
    and the decided signal fire for each (with actor=None, source='expiry').

    ``limit`` caps how many rows this call processes (oldest expiry first) — the
    interactive surfaces pass :func:`lazy_expire_limit`; the scheduled sweep
    passes nothing and drains everything. When a bounded call leaves rows
    behind it logs a warning naming the backlog, because a silently-truncated
    sweep is exactly the state an operator needs to know about.
    """
    if qs is None:
        qs = ApprovalRequest.objects.all()
    now = timezone.now()
    overdue = qs.filter(
        status=ApprovalRequest.Status.PENDING,
        expires_at__isnull=False,
        expires_at__lte=now,
    ).order_by("expires_at")
    if limit is not None and limit >= 0:
        overdue_ids = list(overdue.values_list("pk", flat=True)[: limit + 1])
        truncated = len(overdue_ids) > limit
        overdue_ids = overdue_ids[:limit]
    else:
        overdue_ids = list(overdue.values_list("pk", flat=True))
        truncated = False
    expired = 0
    for pk in overdue_ids:
        updated = ApprovalRequest.objects.filter(
            pk=pk, status=ApprovalRequest.Status.PENDING
        ).update(status=ApprovalRequest.Status.EXPIRED, decided_at=now)
        if updated:
            expired += 1
            req = ApprovalRequest.objects.get(pk=pk)
            _finish(req, actor=None, source="expiry")
    if truncated:
        logger.warning(
            "approvals: lazy expiry capped at %s rows — overdue requests remain. "
            "Run the 'Approvals: expire overdue requests' job (a db_worker on the "
            "default queue) or raise SMALLSTACK_APPROVALS_LAZY_EXPIRE_LIMIT.",
            limit,
        )
    return expired


def pending_for(user: Actor) -> models.QuerySet:
    """The user's decision queue.

    Reads the *actionable* set (pending minus overdue) so the answer is correct
    without paying for a sweep; the scheduled job and the queue view flip the
    overdue rows' stored status.
    """
    return permissions.viewable_requests(user, ApprovalRequest.objects.actionable())
