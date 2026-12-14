"""``access.review.signed`` webhook deliveries already stored carried the whole
signed review (who signed, the typed name, the note, the counts, new and gone
accounts), which needs ``accounts.view_user`` to read; any staff account can
register an endpoint and read stored deliveries (main review G7-1). Their
``data`` is cut to what the event now carries: id, scope, period, status and
when it was signed. A replay sends the cut payload.

One-way: the details are overwritten, so reversing this migration is a no-op
and the cut deliveries stay cut."""

from django.db import migrations

EVENT = "access.review.signed"
KEEP = ("id", "scope", "period_start", "period_end", "status", "signed_at")


def redact(apps, schema_editor):
    try:
        WebhookDelivery = apps.get_model("webhooks", "WebhookDelivery")
    except LookupError:  # a project without webhooks, or not migrated yet
        return
    for delivery in WebhookDelivery.objects.filter(event_type=EVENT):
        payload = dict(delivery.payload or {})
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("restricted"):
            continue
        payload["data"] = {**{k: data[k] for k in KEEP if k in data}, "restricted": True}
        delivery.payload = payload
        delivery.save(update_fields=["payload"])


class Migration(migrations.Migration):
    dependencies = [("access", "0011_membership_notices_need_the_read_bar")]

    operations = [migrations.RunPython(redact, migrations.RunPython.noop)]
