"""What a request's target looked like when it was filed.

An approval is a decision about one state of its target. A request filed to
"publish this schedule" and approved after someone changed the schedule would
publish what nobody reviewed, so ``request_approval`` records a fingerprint of
the target and ``decide`` compares it before an approval lands: a target that
changed or vanished makes the request ``stale`` instead (``services.decide``).

The default fingerprint covers the target's stored fields except its
``auto_now`` / ``auto_now_add`` timestamps (a save that changes nothing must not
make every pending request stale), and on an account its ``last_login`` and
``password`` (signing in rewrites both). A kind narrows it with ``fingerprint=``: a
function of the target returning the JSON-able data its decision depends on, or
``False`` to turn the check off.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from django.db import models

from .registry import get_kind

logger = logging.getLogger(__name__)

CHANGED = "changed"
DELETED = "deleted"


#: Fields of an account (``AbstractBaseUser``) that change when it signs in.
SIGN_IN_FIELDS = frozenset({"last_login", "password"})


def default_fingerprint_data(target: models.Model) -> dict[str, Any]:
    """The target's stored fields, minus what a plain save or a sign-in rewrites."""
    from django.contrib.auth.base_user import AbstractBaseUser

    skip = SIGN_IN_FIELDS if isinstance(target, AbstractBaseUser) else frozenset()
    data: dict[str, Any] = {}
    for field in target._meta.concrete_fields:
        if getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
            continue
        if field.name in skip:
            continue
        data[field.attname] = field.value_from_object(target)
    return data


def fingerprint(kind_key: str, target: models.Model | None) -> str:
    """A SHA-256 of what ``kind_key``'s decision depends on in ``target``,
    or "" when there is nothing to check (no target, or the kind opted out)."""
    if target is None or target.pk is None:
        return ""
    hook = getattr(get_kind(kind_key), "fingerprint", None)
    if hook is False:
        return ""
    data = hook(target) if callable(hook) else default_fingerprint_data(target)
    encoded = json.dumps(data, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def target_change(req: Any) -> str:
    """How ``req``'s target differs from when it was filed: "" (it doesn't, or
    nothing was recorded), :data:`CHANGED` or :data:`DELETED`.

    Fails closed: a kind's fingerprint function that raises counts as a change,
    because an approval whose target can't be checked is not one to apply."""
    if not req.target_fingerprint:
        return ""
    target = req.target
    if target is None:
        return DELETED
    try:
        now = fingerprint(req.kind, target)
    except Exception:  # noqa: BLE001 — refuse rather than approve blind
        logger.exception("approvals: fingerprint failed for %s (%s)", req.pk, req.kind)
        return CHANGED
    if not now:  # the kind turned the check off after this was filed
        return ""
    return "" if now == req.target_fingerprint else CHANGED


def change_message(req: Any, change: str) -> str:
    """The reason a stale request gives its requester and approver."""
    what = req.target_repr or "Its target"
    if change == DELETED:
        return (
            f"{what} was deleted after this request was filed, so there is nothing left to approve. "
            "File a new request if it is still needed."
        )
    return (
        f"{what} changed after this request was filed, so approving it could apply something nobody "
        "reviewed. File a new request for it as it is now."
    )
