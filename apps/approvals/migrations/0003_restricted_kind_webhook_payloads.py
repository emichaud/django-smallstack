"""Webhook deliveries already stored about a request whose kind narrows who may
see it (``view_permission``: an access membership request needs
``accounts.view_user``) carried the request in full: title, reason, account.
Any staff account can read stored deliveries (the deliveries page and REST) and
configure an endpoint, so their ``data`` is cut to what such events now carry
(id, kind, status and the timestamps; main review G5-1). A replay sends the cut
payload. One-way: reversing this migration doesn't bring the details back."""

from django.db import migrations

#: Kinds SmallStack ships with a view_permission, used when the registry
#: (filled at app load) can't be read.
SHIPPED_RESTRICTED = ("access.membership", "access.review_remove")
KEEP = ("id", "kind", "status", "created_at", "updated_at", "decided_at", "expires_at")


def _restricted_kinds() -> set[str]:
    kinds = set(SHIPPED_RESTRICTED)
    try:
        from apps.approvals.registry import all_kinds

        kinds |= {k.key for k in all_kinds() if k.view_permission}
    except Exception:  # noqa: BLE001 — the shipped list still applies
        pass
    return kinds


def redact(apps, schema_editor):
    try:
        WebhookDelivery = apps.get_model("webhooks", "WebhookDelivery")
    except LookupError:  # a project without webhooks, or not migrated yet
        return
    restricted = _restricted_kinds()
    for delivery in WebhookDelivery.objects.filter(event_type__startswith="smallstack_approvals.approvalrequest."):
        payload = dict(delivery.payload or {})
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("kind") not in restricted or data.get("restricted"):
            continue
        payload["data"] = {**{k: data[k] for k in KEEP if k in data}, "restricted": True}
        delivery.payload = payload
        delivery.save(update_fields=["payload"])


class Migration(migrations.Migration):
    dependencies = [("smallstack_approvals", "0002_callback_error_one_line")]

    operations = [migrations.RunPython(redact, migrations.RunPython.noop)]
