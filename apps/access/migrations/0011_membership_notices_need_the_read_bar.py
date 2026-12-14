"""Seeing an access membership request needs ``accounts.view_user`` now (main
review, after G4-2). In-app notices about one, already sent to someone who may
no longer see it (staff holding ``accounts.change_user`` but not
``accounts.view_user``), still carried its title ("Add carol to Support") and a
link. They keep the row (the bell count doesn't jump) but lose the details: the
title becomes "An access membership request (hidden: needs accounts.view_user)",
and the message and the link are cleared. The requester, assignees, superusers
and staff holding ``accounts.view_user`` keep theirs as they were. Emails
already sent can't be recalled.

One-way (G5-3): the titles, messages and links are overwritten, so reversing
this migration (``migrate access 0010``) is a no-op and the redacted notices
stay as they are. Someone who regains sight of a request (``view_user``) sees
the request itself again, just not that old notice's text."""

from django.conf import settings
from django.db import migrations
from django.db.models import Q

KIND = "access.membership"
PREFIX = "approvals.request:"
HIDDEN = "An access membership request (hidden: needs accounts.view_user)"


def redact(apps, schema_editor):
    try:
        Notification = apps.get_model("smallstack_notifications", "Notification")
        ApprovalRequest = apps.get_model("smallstack_approvals", "ApprovalRequest")
    except LookupError:  # a project without notifications or approvals
        return
    Permission = apps.get_model("auth", "Permission")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    perm = Permission.objects.filter(content_type__app_label="accounts", codename="view_user").first()
    has_bar = Q(is_superuser=True)
    if perm is not None:
        has_bar |= Q(is_staff=True) & (Q(user_permissions=perm) | Q(groups__permissions=perm))
    readers = set(User.objects.filter(has_bar).values_list("pk", flat=True))
    for req in ApprovalRequest.objects.filter(kind=KIND).prefetch_related("assignees"):
        own = {req.requested_by_id, *(a.pk for a in req.assignees.all())}
        (
            Notification.objects.filter(subject_key=f"{PREFIX}{req.pk}")
            .exclude(recipient_id__in=readers | own)
            .update(title=HIDDEN, message="", url="")
        )


class Migration(migrations.Migration):
    dependencies = [("access", "0010_membership_requests_group_id")]

    operations = [migrations.RunPython(redact, migrations.RunPython.noop)]
