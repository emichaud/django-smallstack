"""Redact the route parameters an app names (G1-4) in RequestLog.path rows
already stored.

The access API's paths (``…/api/access/users/<user>/groups/<group>/``) say who
was added to which group, and the Activity pages show paths to every staff
account. The middleware now redacts the parameters an app registers with
``redaction.redact_route_params`` as it records a request; this rewrites the
rows an upgraded deployment already holds, keeping the route shape
(``…/users/***/groups/***/``). Irreversible on purpose: the reverse is a no-op.
"""

from django.db import migrations
from django.db.models import Q


def redact_paths(apps, schema_editor):
    from apps.smallstack.redaction import _ROUTE_PARAMS, redact_path

    if not _ROUTE_PARAMS:
        return
    RequestLog = apps.get_model("activity", "RequestLog")
    candidates = Q()
    for fragment in _ROUTE_PARAMS:
        candidates |= Q(route__contains=fragment)
    pairs = RequestLog.objects.filter(candidates).order_by().values_list("path", "route").distinct()
    for path, route in list(pairs):
        redacted = redact_path(path, route)[:2048]
        if redacted != path:
            RequestLog.objects.filter(path=path, route=route).update(path=redacted)


class Migration(migrations.Migration):
    dependencies = [
        ("activity", "0006_request_log_viewed_as"),
    ]

    operations = [
        migrations.RunPython(redact_paths, migrations.RunPython.noop),
    ]
