"""Make ``User.email`` unique case-insensitively (eval 48, S1-7).

Before the constraint is added, the migration looks for accounts whose emails
differ only in case (the profile form used to allow it). It doesn't guess which
account should keep the address: it stops with the list and how to fix it, and
no account is changed. Fix the duplicates and run ``migrate`` again.

The refusal is a ``CommandError`` so ``migrate`` prints it as one message, not
a traceback (eval 48 G3-4). Other apps' migrations earlier in the same run may
already have applied; they're additive.
"""

from django.core.management import CommandError
from django.db import migrations, models
from django.db.models import Count
from django.db.models.functions import Lower


class CaseVariantEmails(CommandError, RuntimeError):
    """Accounts share an email that differs only in case. A ``CommandError``
    (``migrate`` prints just the message) and still a ``RuntimeError``."""


def refuse_case_variant_duplicates(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    dupes = (
        User.objects.using(schema_editor.connection.alias)
        .exclude(email__isnull=True)
        .exclude(email="")
        .annotate(email_lower=Lower("email"))
        .values("email_lower")
        .annotate(n=Count("pk"))
        .filter(n__gt=1)
        .order_by("email_lower")
    )
    clashes = []
    for row in dupes:
        accounts = (
            User.objects.using(schema_editor.connection.alias)
            .filter(email__iexact=row["email_lower"])
            .order_by("pk")
            .values_list("pk", "username", "email")
        )
        clashes.append(", ".join(f"#{pk} {username} <{email}>" for pk, username, email in accounts))
    if clashes:
        lines = "\n  ".join(clashes)
        raise CaseVariantEmails(
            "accounts.0004 makes user emails unique regardless of case, but these accounts share an email "
            f"that differs only in case:\n  {lines}\n"
            "Decide which account keeps each address and clear or change the others' emails (the User Manager, "
            "or `manage.py shell`: User.objects.filter(pk=<id>).update(email=None)), then run migrate again. "
            "No account was changed."
        )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_logincode"),
    ]

    operations = [
        migrations.RunPython(refuse_case_variant_duplicates, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="user",
            constraint=models.UniqueConstraint(
                Lower("email"),
                name="accounts_user_email_ci_unique",
                violation_error_message="A user with that email address already exists.",
            ),
        ),
    ]
