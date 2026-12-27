"""The groups approvals ships: one per job, for people and for the API tokens
limited to them (see apps/access and apps/smallstack/token_groups.py)."""

from apps.access.registry import register_group

register_group(
    "Approval requester",
    description="Files approval requests and follows them; decides none.",
    permissions=[
        "smallstack_approvals.view_approvalrequest",
        "smallstack_approvals.add_approvalrequest",
    ],
    app_label="smallstack_approvals",
)
