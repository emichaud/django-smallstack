"""The groups webhooks ships: one per job, for people and for the API tokens
limited to them (see apps/access and apps/smallstack/token_groups.py)."""

from apps.access.registry import register_group

register_group(
    "Webhook operator",
    description="Watches webhook deliveries, and tests and replays them; changes no endpoint.",
    permissions=[
        "webhooks.view_webhookendpoint",
        "webhooks.view_webhookdelivery",
        "webhooks.view_webhookreceiver",
        "webhooks.view_webhookreceipt",
        "webhooks.add_webhookdelivery",
    ],
    app_label="webhooks",
)
