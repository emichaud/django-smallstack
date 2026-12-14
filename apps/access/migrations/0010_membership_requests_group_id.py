"""Pending membership requests filed before they carried their group's id
(main review T4-1): fill ``context.group_id`` from the name when the name still
names the group it did when the request was filed. A request whose group name
moved since (a group renamed away from it or into it, created or deleted under
it) is left without one; approving it is then refused (``approvals.proposal``)
rather than guessed."""

from django.db import migrations
from django.db.models import Q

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
        # Any rename from or into the name, or a group created or deleted
        # under it, since filing: the group holding it may not be the one the
        # request was filed for (G1-5), so no id is guessed.
        moved = AccessEvent.objects.filter(
            Q(kind="group_renamed", detail__from=name)
            | Q(kind="group_renamed", detail__to=name)
            | Q(kind__in=["group_created", "group_deleted"], group_label=name),
            at__gte=req.created_at,
        ).exists()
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
