"""The groups runbook ships: one per job, for people and for the API tokens
limited to them (see apps/access and apps/smallstack/token_groups.py)."""

from apps.access.registry import register_group

register_group(
    "Runbook reader",
    description="Reads runbooks and their documents.",
    permissions=[
        "smallstack_runbook.view_runbook",
        "smallstack_runbook.view_section",
        "smallstack_runbook.view_document",
        "smallstack_runbook.view_documentversion",
    ],
    app_label="smallstack_runbook",
)

register_group(
    "Runbook editor",
    description="Reads, writes and moves runbook documents; deletes none.",
    permissions=[
        "smallstack_runbook.view_runbook",
        "smallstack_runbook.view_section",
        "smallstack_runbook.view_document",
        "smallstack_runbook.view_documentversion",
        "smallstack_runbook.add_document",
        "smallstack_runbook.change_document",
    ],
    app_label="smallstack_runbook",
)
