"""``migration_doctor``: what in a deploy's migrations locks a Postgres table or
breaks the release still serving (apps/smallstack/migration_checks.py)."""

from __future__ import annotations

import json
import uuid
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import migrations, models
from django.db.migrations.state import ProjectState

from apps.smallstack.migration_checks import ERROR, INFO, WARNING, _Inspector, check_migrations

pytestmark = pytest.mark.django_db


def _state() -> ProjectState:
    """A state with one existing table, shop.Order."""
    state = ProjectState()
    migrations.CreateModel(
        "Order",
        [
            ("id", models.AutoField(primary_key=True)),
            ("note", models.CharField(max_length=200, null=True)),
            ("code", models.CharField(max_length=40)),
        ],
    ).state_forwards("shop", state)
    return state


def _findings(*operations, postgres=True, fresh=None):
    state = _state()
    inspector = _Inspector("shop", migrations.Migration("0002_change", "shop"), postgres=postgres, fresh=fresh or set())
    for op in operations:
        inspector.inspect(op, state)
        op.state_forwards("shop", state)
    return [(f.severity, f.message) for f in inspector.findings]


def _severities(*operations, **kwargs):
    return [s for s, _ in _findings(*operations, **kwargs)]


def test_a_plain_nullable_column_is_fine():
    assert _findings(migrations.AddField("order", "extra", models.TextField(null=True))) == []


def test_a_column_with_a_lasting_default_is_fine():
    assert _findings(migrations.AddField("order", "flag", models.BooleanField(db_default=False))) == []
    both = models.IntegerField(default=0, db_default=0)
    assert _findings(migrations.AddField("order", "count", both)) == []


def test_a_model_default_alone_is_not_a_lasting_default():
    """``default=`` back-fills the existing rows, then Django drops the column's
    DEFAULT, so the release still serving inserts NULL (evaluation 56, P1-8/P1-9:
    activity 0008 and dashboards 0019 shipped like this and passed the doctor)."""
    op = migrations.AddField("order", "reads_log", models.BooleanField(default=False))
    [(severity, message)] = _findings(op)
    assert severity == WARNING and "NOT NULL with no lasting default" in message and "default=" in message


def test_a_synthetic_migration_with_a_model_default_is_reported_by_the_command(tmp_path, monkeypatch, settings):
    """The real path: an unapplied migration file on disk, read by ``migration_doctor``.

    activity's migrations are copied into a package of their own (all applied
    here), plus one unapplied AddField of a NOT NULL boolean with default=False."""
    import shutil
    import sys
    from pathlib import Path

    import apps.activity.migrations as real

    pkg = tmp_path / "p19_migs"
    shutil.copytree(Path(real.__file__).parent, pkg, ignore=shutil.ignore_patterns("__pycache__"))
    latest = max(p.stem for p in pkg.glob("0*.py"))
    (pkg / "0099_p19_flag.py").write_text(
        "from django.db import migrations, models\n\n\n"
        "class Migration(migrations.Migration):\n"
        f"    dependencies = [('activity', '{latest}')]\n"
        "    operations = [migrations.AddField('requestlog', 'p19_flag', models.BooleanField(default=False))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    settings.MIGRATION_MODULES = {**getattr(settings, "MIGRATION_MODULES", {}), "activity": "p19_migs"}
    out = StringIO()
    try:
        with pytest.raises(CommandError):  # --strict: a warning fails the deploy gate
            call_command("migration_doctor", "activity", "--postgres", "--strict", "--json", stdout=out)
    finally:
        for name in [m for m in sys.modules if m == "p19_migs" or m.startswith("p19_migs.")]:
            del sys.modules[name]
    found = json.loads(out.getvalue())["findings"]
    assert [(f["migration"], f["severity"]) for f in found] == [("0099_p19_flag", WARNING)], found
    assert "requestlog.p19_flag" in found[0]["message"] and "no lasting default" in found[0]["message"]


def test_the_unreleased_migrations_keep_the_release_still_serving_working():
    """activity 0008 and dashboards 0019 add NOT NULL booleans: with db_default the
    v0.42.0 code still inserts during the deploy (evaluation 56, P1-8)."""
    found = check_migrations(include_applied=True, postgres=True)
    for app_label, name in (("activity", "0008_request_log_reads_log"),
                            ("smallstack_dashboards", "0019_metric_empty_as_no_data")):
        assert [f.message for f in found if f.app_label == app_label and f.migration == name] == []


def test_not_null_with_a_one_off_default_breaks_the_release_still_serving():
    op = migrations.AddField("order", "label", models.CharField(max_length=9, default="x"), preserve_default=False)
    [(severity, message)] = _findings(op)
    assert severity == WARNING and "NOT NULL with no lasting default" in message


def test_a_unique_column_with_a_callable_default_fails_outright():
    op = migrations.AddField("order", "token", models.UUIDField(default=uuid.uuid4, unique=True))
    assert ERROR in _severities(op)


def test_an_index_locks_writes_on_postgres_and_is_only_info_elsewhere():
    op = migrations.AddIndex("order", models.Index(fields=["code"], name="order_code"))
    assert _severities(op) == [WARNING]
    assert _severities(op, postgres=False) == [INFO]


def test_building_it_concurrently_is_fine():
    # django.contrib.postgres.operations' own needs psycopg; it's an AddIndex by another name.
    class AddIndexConcurrently(migrations.AddIndex):
        pass

    assert _findings(AddIndexConcurrently("order", models.Index(fields=["code"], name="order_code"))) == []


def test_a_foreign_key_builds_an_index_and_checks_every_row():
    op = migrations.AddField("order", "owner", models.ForeignKey("auth.User", models.CASCADE, null=True))
    [(severity, message)] = _findings(op)
    assert severity == WARNING and "foreign key check" in message


def test_set_not_null_and_type_changes_are_reported():
    assert WARNING in _severities(migrations.AlterField("order", "note", models.CharField(max_length=200)))
    rewrite = _findings(migrations.AlterField("order", "code", models.CharField(max_length=20)))
    assert any("max_length shrinks" in m for _, m in rewrite)
    assert _findings(migrations.AlterField("order", "code", models.CharField(max_length=80))) == []  # growing is cheap


def test_dropping_or_renaming_breaks_the_release_still_serving():
    assert _severities(migrations.RemoveField("order", "code")) == [WARNING]
    assert _severities(migrations.RenameField("order", "code", "sku")) == [WARNING]
    assert _severities(migrations.RenameModel("Order", "Purchase")) == [WARNING]
    assert _severities(migrations.DeleteModel("Order")) == [WARNING]


def test_constraints():
    unique = migrations.AddConstraint("order", models.UniqueConstraint(fields=["code"], name="order_code_uniq"))
    check = migrations.AddConstraint("order", models.CheckConstraint(condition=models.Q(code__gt=""), name="code_set"))
    assert "duplicate" in _findings(unique)[0][1] and "AddConstraintNotValid" in _findings_hint(check)


def _findings_hint(op):
    state = _state()
    inspector = _Inspector("shop", migrations.Migration("0002_change", "shop"), postgres=True, fresh=set())
    inspector.inspect(op, state)
    return inspector.findings[0].hint


def test_a_table_this_deploy_creates_is_left_alone():
    fresh = {("shop", "order")}
    op = migrations.AddIndex("order", models.Index(fields=["code"], name="order_code"))
    assert _findings(op, migrations.RemoveField("order", "code"), fresh=fresh) == []


def test_a_table_created_earlier_in_the_same_migration_is_new():
    create = migrations.CreateModel(
        "Line", [("id", models.AutoField(primary_key=True)), ("sku", models.CharField(max_length=9))]
    )
    index = migrations.AddIndex("line", models.Index(fields=["sku"], name="line_sku"))
    assert _findings(create, index) == []


def test_run_python_without_reverse_is_info():
    assert _severities(migrations.RunPython(lambda apps, schema: None)) == [INFO]
    assert _findings(migrations.RunPython(lambda a, s: None, migrations.RunPython.noop)) == []


# -- over the real migrations --------------------------------------------------------


def test_no_shipped_migration_fails_outright():
    assert [f for f in check_migrations(include_applied=True, postgres=True) if f.severity == ERROR] == []


def test_a_migrated_database_has_nothing_unapplied_to_report():
    assert check_migrations() == []


def test_the_command_reports_and_exits_by_severity():
    out = StringIO()
    call_command("migration_doctor", "--all", "--postgres", "--json", "smallstack_notifications", stdout=out)
    data = json.loads(out.getvalue())
    assert data["counts"].get("warning", 0) >= 1 and all(f["applied"] for f in data["findings"])
    with pytest.raises(CommandError):
        call_command(
            "migration_doctor", "--all", "--postgres", "--strict", "smallstack_notifications", stdout=StringIO()
        )
    out = StringIO()
    call_command("migration_doctor", stdout=out)
    assert "No findings in the unapplied migrations." in out.getvalue()


# -- the reviewed marker (T3-7) -------------------------------------------------------------


def test_reviewed_quiets_warnings_but_never_an_error():
    from apps.smallstack.migration_checks import Finding, as_reviewed

    warning = Finding(WARNING, "shop", "0002", "op", "Builds an index.")
    error = Finding(ERROR, "shop", "0002", "op", "unique with a callable default.")
    assert as_reviewed(warning).severity == INFO and "(marked reviewed)" in as_reviewed(warning).message
    assert as_reviewed(error).severity == ERROR  # it fails whatever the table's size: --strict still fails
    assert "fails on any table with rows" in as_reviewed(error).message


def test_the_marker_is_a_comment_line_of_its_own():
    from apps.smallstack.migration_checks import is_reviewed_source

    assert is_reviewed_source("# migration_doctor: reviewed\nfrom django.db import migrations\n")
    assert is_reviewed_source("class Migration:\n    # migration_doctor: reviewed\n    atomic = True\n")
    # G1-9: not a line inside a docstring, nor a comment that says more
    assert not is_reviewed_source('"""\n# migration_doctor: reviewed\n"""\nfrom django.db import migrations\n')
    assert not is_reviewed_source("# migration_doctor: reviewed — not really\n")
    assert not is_reviewed_source("x = 1  # migration_doctor: reviewed\n")  # G3-11: after code
    assert not is_reviewed_source('HELP = "add # migration_doctor: reviewed to quiet it"\n')
    assert not is_reviewed_source("# TODO: migration_doctor: reviewed once we know the table size\n")
    assert not is_reviewed_source("from django.db import migrations\n")
