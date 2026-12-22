"""Redact the route parameters an app names (G1-4) in LogRecord rows already
captured (G3-3).

A 404 or 405 on the access API logs the path (``Not Found:`` / ``Method Not
Allowed: …/api/access/users/<user>/groups/<group>/``), which says who was
added to which group, and the log viewer shows those lines to every staff
account. The redactors now apply the routes an app registers with
``redaction.redact_route_params`` as a record is written (C4-7), and
``activity 0007`` rewrote the request log; this rewrites the message,
traceback and ``extra`` of the records an upgraded deployment captured before,
with the same ``redact_text``. Irreversible on purpose: the reverse is a no-op.
"""

from django.db import migrations
from django.db.models import Q, TextField
from django.db.models.functions import Cast


def _redact_extra(value, redact_text):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: _redact_extra(v, redact_text) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_extra(v, redact_text) for v in value]
    return value


def redact_rows(apps, schema_editor):
    from apps.smallstack.redaction import _ROUTE_TEXT, redact_text

    if not _ROUTE_TEXT:
        return
    LogRecord = apps.get_model("telemetry", "LogRecord")
    candidates = Q()
    for fragment in _ROUTE_TEXT:
        candidates |= Q(message__contains=fragment) | Q(exc_text__contains=fragment) | Q(extra_text__contains=fragment)
    rows = LogRecord.objects.annotate(extra_text=Cast("extra", TextField())).filter(candidates).order_by()
    for row in rows.iterator():
        message = redact_text(row.message)
        exc_text = redact_text(row.exc_text)
        extra = _redact_extra(row.extra, redact_text)
        if (message, exc_text, extra) != (row.message, row.exc_text, row.extra):
            LogRecord.objects.filter(pk=row.pk).update(message=message, exc_text=exc_text, extra=extra)


class Migration(migrations.Migration):
    dependencies = [
        ("telemetry", "0002_redact_token_text"),
    ]

    operations = [
        migrations.RunPython(redact_rows, migrations.RunPython.noop),
    ]
