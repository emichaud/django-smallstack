"""Pending membership requests filed before they carried their group's id
(main review T4-1): fill ``context.group_id`` from the name when the name still
names the group it did when the request was filed. A request whose group name
was renamed away or re-created since is left without one; approving it is then
refused (``approvals.proposal``) rather than guessed."""

from django.db import migrations

KIND = "access.membership"


def backfill(apps, schema_editor):
    try:
        # No hard dependency on the approvals app: a project without it (or a
        # fresh database, where it isn't migrated yet) has no requests to fill.
        ApprovalRequest = apps.get_model("smallstack_approvals", "ApprovalRequest")
    except LookupError:
        return
    Group = apps.get_model("auth", "Group")
    AccessEvent = apps.get_model("access", "AccessEvent")
    for req in ApprovalRequest.objects.filter(kind=KIND, status="pending"):
        context = dict(req.context or {})
        if isinstance(context.get("group_id"), int):
            continue
        name = str(context.get("group", ""))
        group = Group.objects.filter(name=name).first() if name else None
        if group is None:
            continue
        moved = (
            AccessEvent.objects.filter(kind="group_renamed", at__gte=req.created_at, detail__from=name).exists()
            or AccessEvent.objects.filter(kind="group_created", at__gte=req.created_at, group_label=name).exists()
        )
        if moved:
            continue
        context["group_id"] = group.pk
        req.context = context
        req.save(update_fields=["context"])


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0009_identity_link_events"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
