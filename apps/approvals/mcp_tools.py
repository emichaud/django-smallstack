"""MCP tools — the agent-facing half of the human-in-the-loop gate.

Three custom tools (house tool-count discipline; the enable_mcp factory
already provides list/get from the CRUDView's LIST/DETAIL actions):

- ``request_approval`` — an agent files a request and then polls
  ``get_approval`` (or listens on a webhook) until a human decides. This is
  the canonical HITL pattern: the agent asks, a person answers.
- ``decide_approval`` — any authenticated identity may *call* it; eligibility
  (assignee / staff / the kind's ``can_decide`` hook / no self-approval) is
  enforced in the service, exactly as on the web and REST surfaces. It used to
  be additionally staff-tier, which made MCP the one surface where a non-staff
  assignee could not do what the documented model says they can — and where a
  staff user's own login token was refused.
- ``review_approvals`` — the decider's half, as an MCP App: shows the requests
  the caller can decide as an interactive card in the chat (hosts with the MCP
  Apps extension), whose Approve / Reject buttons call ``decide_approval``
  through the host. Its text result is the same list, so a host without the
  extension still gets a usable answer. The card is UX, not a new gate: every
  decision still goes through ``services.decide`` and its eligibility rules —
  including no self-approval, which is why the requester's own chat cannot
  approve a request its agent just filed.

Errors are returned as ``{"error": {"code": …, "message": …}}``. The MCP view
turns any top-level ``error`` key into ``isError: true``, so a refusal is
distinguishable from a success at the protocol level and ``code`` is branchable
without parsing prose.

Registration is recorded AND performed so the MCP test suite's
``clear_registry_for_tests()`` can be undone by ``register_approvals_tools()``
(telemetry precedent; see tests/conftest.py).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from apps.mcp.server import ToolError, current_context, register_ui_resource, tool, tool_error, ui_meta
from apps.smallstack.token_groups import needs

from .resolvers import resolve_assignees, resolve_target

logger = logging.getLogger(__name__)

_SPECS: list[tuple] = []


Handler = Callable[..., Any]


def _register(name: str, description: str, schema: dict[str, Any], **opts: Any) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        _SPECS.append((name, description, schema, opts, fn))
        tool(name, description, schema, **opts)(fn)
        return fn

    return decorator


def register_approvals_tools() -> int:
    """Re-apply every registration. Idempotent; returns the tool count."""
    _register_review_app()
    for name, description, schema, opts, fn in _SPECS:
        tool(name, description, schema, **opts)(fn)
    return len(_SPECS)


Status = Literal["pending", "approved", "rejected", "canceled", "expired", "stale"]


class ApprovalPayload(TypedDict):
    """One approval request, as request_approval / decide_approval return it."""

    id: int
    kind: str
    title: str
    description: str
    status: Status
    terminal: Annotated[bool, "True once the status is no longer 'pending'."]
    context: Annotated[Any, "The payload the requesting agent supplied."]
    target: Annotated[str | None, "The business row, as 'app_label.model:pk'."]
    target_repr: str
    assignees: list[str]
    requested_by: str | None
    decided_by: str | None
    decided_at: str | None
    decision_note: str
    callback_error: Annotated[str, "Non-empty: the approved side effect failed."]
    expires_at: str | None
    created_at: str


class ReviewEntry(ApprovalPayload):
    kind_label: str
    can_decide: bool
    refusal: Annotated[str, "Why the caller may not decide it, or empty."]
    url: Annotated[str | None, "The request's page in SmallStack."]


class ReviewResult(TypedDict):
    """What review_approvals returns; the card renders ``requests``."""

    count: int
    requests: list[ReviewEntry]
    note: str


def _err(code: str, message: str) -> ToolError:
    """A structured refusal. ``code`` is the stable, branchable part."""
    return tool_error(code, message)


def _serialize(req: Any) -> ApprovalPayload:
    """Everything an agent needs to close its loop without a second call.

    ``target``/``target_repr`` say what the request points at, ``context`` is the
    payload the agent itself supplied, ``decided_at`` times the outcome, and
    ``callback_error`` is the only way an agent can learn that the approved side
    effect *failed* — without it a broken callback came back as a clean
    ``{"status": "approved"}``.
    """
    return {
        "id": req.pk,
        "kind": req.kind,
        "title": req.title,
        "description": req.description,
        "status": req.status,
        "terminal": req.status != "pending",
        "context": req.context,
        # Both read from the model properties rather than recomputing the dotted
        # identity here, so this payload and the REST serializer (which exposes
        # the same two properties) cannot drift apart. The keys stay short —
        # `target`/`assignees` — because this payload is hand-built and flat;
        # REST reaches the same values as `target_ref`/`assignee_usernames`,
        # since `target` and `assignees` are already taken there by the instance
        # and the M2M.
        "target": req.target_ref,
        "target_repr": req.target_repr,
        "assignees": req.assignee_usernames,
        "requested_by": getattr(req.requested_by, "username", None),
        "decided_by": getattr(req.decided_by, "username", None),
        "decided_at": req.decided_at.isoformat() if req.decided_at else None,
        "decision_note": req.decision_note,
        # Non-empty ⇒ the decision stands but the kind's side effect raised.
        "callback_error": req.callback_error_summary,
        "expires_at": req.expires_at.isoformat() if req.expires_at else None,
        "created_at": req.created_at.isoformat(),
    }


@_register(
    "request_approval",
    (
        "File a human-approval request and return its id and status. A human "
        "decides it in the SmallStack console (or an app's own review page). "
        "Then poll get_approval, passing that value as 'id' — roughly every 30 "
        "seconds — until its 'status' is no longer 'pending'; the statuses are "
        "pending / approved / rejected / canceled / expired / stale, and only "
        "'approved' means go ahead. The reply's "
        "'expires_at' is the loop's deadline; when it is null the request never "
        "expires on its own, so cap your own polling and stop. After approval, "
        "check 'callback_error' — non-empty means the approved side effect "
        "itself failed. kind must be a registered approval kind; the error lists "
        "the known kinds. Optional target ('app_label.model:pk') attaches the "
        "request to a business row so the human sees what it is about."
    ),
    {
        "type": "object",
        "required": ["kind", "title"],
        "properties": {
            "kind": {"type": "string", "description": "Registered approval kind key."},
            "title": {"type": "string", "description": "What needs approving, for the human."},
            "description": {"type": "string"},
            "context": {"type": "object", "description": "Kind-specific card payload."},
            "target": {
                "type": "string",
                "description": "Business row this is about, as 'app_label.model:pk'.",
            },
            "assignees": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Usernames who should decide. Only accepted for kinds that "
                    "declare an `assignable` allowlist."
                ),
            },
            "expires_in_minutes": {"type": "integer"},
        },
        "additionalProperties": False,
    },
    limited_gate=needs("smallstack_approvals.add_approvalrequest"),
    write=True,
)
def request_approval_tool(args: dict[str, Any]) -> ApprovalPayload | ToolError:
    from datetime import timedelta

    from . import services

    user = current_context().user
    expires_in = None
    if args.get("expires_in_minutes") is not None:
        expires_in = timedelta(minutes=int(args["expires_in_minutes"]))

    def _file() -> ApprovalPayload | ToolError:
        kind_key = str(args["kind"])
        target, terr = resolve_target(args.get("target"), user)
        if terr:
            return _err("bad_target", terr)
        assignees, aerr = resolve_assignees(args.get("assignees"), kind_key=kind_key)
        if aerr:
            return _err("bad_assignees", aerr)
        try:
            req = services.request_approval(
                kind=kind_key,
                title=str(args["title"]),
                actor=user,
                description=str(args.get("description") or ""),
                context=args.get("context") or {},
                target=target,
                assignees=assignees,
                expires_in=expires_in,
                require_known_kind=True,
                remote=True,
                source="MCP",
            )
        except services.NotRemotelyFileable as exc:
            return _err("not_permitted", str(exc))
        except services.UnknownKind as exc:
            return _err("unknown_kind", str(exc))
        except services.TooManyPending as exc:
            return _err("too_many_pending", str(exc))
        except services.ApprovalsDisabled as exc:
            return _err("disabled", str(exc))
        return _serialize(req)

    return _file()


@_register(
    "decide_approval",
    (
        "Approve or reject a pending approval request as the calling user. "
        "Returns the decided request. On failure the reply has an 'error' with a "
        "code: 'not_found' (no such request, or not visible to you), "
        "'not_eligible' (you may not decide this one — e.g. it is your own "
        "request), or 'conflict' (someone or something already decided it; read "
        "'status' from get_approval instead of retrying)."
    ),
    {
        "type": "object",
        "required": ["id", "approved"],
        "properties": {
            "id": {"type": "integer"},
            "approved": {"type": "boolean"},
            "note": {"type": "string"},
        },
        "additionalProperties": False,
    },
    limited_gate=needs("smallstack_approvals.change_approvalrequest"),
    write=True,
)
def decide_approval_tool(args: dict[str, Any]) -> ApprovalPayload | ToolError:
    from . import permissions, services
    from .models import ApprovalRequest

    user = current_context().user

    def _decide() -> ApprovalPayload | ToolError:
        req = (
            permissions.viewable_requests(user, ApprovalRequest.objects.all())
            .filter(pk=int(args["id"]))
            .first()
        )
        if req is None:
            return _err(
                "not_found", f"No approval request {args['id']} (or not visible to you)."
            )
        try:
            req = services.decide(
                req,
                actor=user,
                approved=bool(args["approved"]),
                note=str(args.get("note") or ""),
                source="MCP",
            )
        except services.NotEligible as exc:
            return _err("not_eligible", str(exc))
        except services.NotPending as exc:
            return _err("conflict", str(exc))
        except services.ApprovalsDisabled as exc:
            return _err("disabled", str(exc))
        return _serialize(req)

    return _decide()


# ---------------------------------------------------------------------------
# review_approvals — the decision card as an MCP App
# ---------------------------------------------------------------------------

REVIEW_APP_URI = "ui://smallstack/approvals/review"
_APP_DIR = Path(__file__).resolve().parent / "mcp_app"
_REVIEW_LIMIT = 10
_REVIEW_SCAN = 50


_REVIEW_SHELL = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Approvals</title>
<style>{css}</style>
</head>
<body>
<main id="app" aria-live="polite"><p class="muted">Loading approval requests…</p></main>
<script>{js}</script>
</body>
</html>
"""


def render_review_app() -> str:
    """The card's self-contained HTML, its CSS and JS inlined.

    The host renders this page in its own sandbox, never a browser tab of ours,
    so SmallStack's ``script-src 'self'`` rule does not apply and the page must
    carry its script inline. The shell lives here as a string, not as an .html
    file, so the repo's inline-script check (which scans every .html) keeps
    holding for real pages; the CSS and JS stay plain files under ``mcp_app/``
    to be read and linted as such. Read on each call; it is a few KB.
    """
    css = (_APP_DIR / "review.css").read_text(encoding="utf-8")
    js = (_APP_DIR / "review.js").read_text(encoding="utf-8")
    return _REVIEW_SHELL.replace("{css}", css, 1).replace("{js}", js, 1)


def _register_review_app() -> None:
    register_ui_resource(
        REVIEW_APP_URI,
        "Approval decision card",
        "Pending approval requests with Approve / Reject buttons.",
        render_review_app,
        ui={"prefersBorder": True},
    )


_register_review_app()


def _console_url(req: Any) -> str | None:
    """An absolute link to the request's console page, when the call came over HTTP."""
    from django.urls import reverse

    from apps.mcp.oauth import absolute_url

    request = current_context().request
    if request is None:
        return None
    return absolute_url(request, reverse("approvals/requests-detail", args=[req.pk]))


def _review_entry(req: Any, user: Any) -> ReviewEntry:
    from . import permissions
    from .registry import get_kind

    kind = get_kind(req.kind)
    refusal = permissions.decide_refusal(user, req) if req.is_pending else ""
    return {
        **_serialize(req),
        "kind_label": (kind.label if kind is not None and kind.label else req.kind),
        "can_decide": req.is_pending and not refusal,
        "refusal": refusal,
        "url": _console_url(req),
    }


@_register(
    "review_approvals",
    (
        "Show the approval requests waiting on the calling user as an "
        "interactive card where they approve or reject each one themselves. "
        "Use this when the user asks what needs their approval, or to review "
        "one request (pass its 'id'). Without 'id' it returns up to 10 pending "
        "requests the user is eligible to decide, oldest first; with 'id' it "
        "returns that one request whatever its status. Do not decide on the "
        "user's behalf after showing the card: the human clicks Approve or "
        "Reject in it."
    ),
    {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "description": "One request to review."},
        },
        "additionalProperties": False,
    },
    limited_gate=needs("smallstack_approvals.view_approvalrequest"),
    meta=ui_meta(REVIEW_APP_URI),
)
def review_approvals_tool(args: dict[str, Any]) -> ReviewResult | ToolError:
    from . import permissions
    from .models import ApprovalRequest

    user = current_context().user

    if args.get("id") is not None:
        visible = permissions.viewable_requests(user, ApprovalRequest.objects.all())
        req = visible.filter(pk=int(args["id"])).first()
        if req is None:
            return _err("not_found", f"No approval request {args['id']} (or not visible to you).")
        entries = [_review_entry(req, user)]
    else:
        entries = []
        candidates = (
            permissions.viewable_requests(user, ApprovalRequest.objects.actionable())
            .select_related("requested_by", "decided_by")
            .order_by("created_at")[:_REVIEW_SCAN]
        )
        for req in candidates:
            if permissions.can_decide(user, req):
                entries.append(_review_entry(req, user))
                if len(entries) >= _REVIEW_LIMIT:
                    break

    return {
        "count": len(entries),
        "requests": entries,
        "note": (
            "Shown to the user as a decision card; they approve or reject in it."
            if entries
            else "Nothing is waiting on this user."
        ),
    }
