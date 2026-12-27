"""The groups calendar ships: one per job, for people and for the API tokens
limited to them (see apps/access and apps/smallstack/token_groups.py)."""

from apps.access.registry import register_group

register_group(
    "Event editor",
    description="Reads, adds and changes calendar events; deletes none.",
    permissions=[
        "smallstack_calendar.view_event",
        "smallstack_calendar.add_event",
        "smallstack_calendar.change_event",
    ],
    app_label="smallstack_calendar",
)
