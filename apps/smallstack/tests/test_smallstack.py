"""Tests for the SmallStack backup system, timezone middleware, template tags, and topbar nav."""

import zoneinfo
from datetime import datetime
from datetime import timezone as dt_timezone

import pytest
from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from ..context_processors import _resolve_nav_items
from ..middleware import TimezoneMiddleware
from ..models import BackupRecord
from .html_support import element, has_element, render_page

User = get_user_model()


@pytest.fixture
def user(db):
    """Create a regular test user."""
    return User.objects.create_user(
        username="testuser",
        email="test@example.com",
        password="testpass123",
    )


@pytest.fixture
def superuser(db):
    """A superuser: the Backups pages are theirs alone (evaluation 48, T1-8)."""
    return User.objects.create_superuser(username="rootuser", email="root@example.com", password="testpass123")


@pytest.fixture
def staff_user(db):
    """Create a staff test user."""
    return User.objects.create_user(
        username="staffuser",
        email="staff@example.com",
        password="testpass123",
        is_staff=True,
    )


@pytest.fixture
def success_record(db):
    """Create a successful backup record."""
    return BackupRecord.objects.create(
        filename="db-20260308-120000.sqlite3",
        file_size=100000,
        duration_ms=15,
        status="success",
        triggered_by="manual",
    )


@pytest.fixture
def failed_record(db):
    """Create a failed backup record."""
    return BackupRecord.objects.create(
        filename="",
        file_size=0,
        duration_ms=5,
        status="failed",
        error_message="disk full",
        triggered_by="command",
    )


@pytest.fixture
def pruned_record(db):
    """Create a pruned backup record (success record with pruned_at set)."""
    return BackupRecord.objects.create(
        filename="db-20260301-080000.sqlite3",
        file_size=95000,
        duration_ms=12,
        status="success",
        triggered_by="scheduler",
        pruned_at=timezone.now(),
    )


# ── Model Tests ──────────────────────────────────────────────


class TestBackupRecordModel:
    """Tests for the BackupRecord model."""

    def test_str_success(self, success_record):
        assert str(success_record) == "db-20260308-120000.sqlite3 (success)"

    def test_str_failed(self, failed_record):
        assert str(failed_record) == "failed (failed)"

    def test_ordering(self, success_record, failed_record):
        """Most recent records should come first."""
        records = list(BackupRecord.objects.all())
        assert records[0] == failed_record  # created second = more recent
        assert records[1] == success_record

    def test_get_absolute_url(self, success_record):
        url = success_record.get_absolute_url()
        assert url == f"/smallstack/backups/{success_record.pk}/"

    def test_is_pruned_false(self, success_record):
        assert success_record.is_pruned is False

    def test_is_pruned_true(self, pruned_record):
        assert pruned_record.is_pruned is True

    def test_file_exists_no_filename(self, failed_record):
        assert failed_record.file_exists is False

    def test_file_exists_pruned_short_circuits(self, pruned_record):
        """Pruned records should return False without checking disk."""
        assert pruned_record.file_exists is False

    def test_file_exists_missing_file(self, success_record):
        """File doesn't exist on disk, so file_exists should be False."""
        assert success_record.file_exists is False


# ── Prune Logic Tests ────────────────────────────────────────


class TestPruneBackups:
    """Tests for the _prune_backups helper."""

    @override_settings(BACKUP_RETENTION=None)
    def test_prune_returns_empty_when_no_retention(self, db):
        from ..views import _prune_backups

        result = _prune_backups(keep=None)
        assert result == []

    @override_settings(BACKUP_RETENTION=2)
    def test_prune_marks_records_with_pruned_at(self, db, tmp_path):
        """Pruning should set pruned_at on the original success record."""
        from ..views import _prune_backups

        # Create 3 backup files
        for i in range(3):
            fname = f"db-20260301-00000{i}.sqlite3"
            (tmp_path / fname).write_bytes(b"x" * 100)
            BackupRecord.objects.create(
                filename=fname,
                file_size=100,
                duration_ms=5,
                status="success",
                triggered_by="manual",
            )

        with override_settings(BACKUP_DIR=str(tmp_path), BACKUP_RETENTION=2):
            pruned = _prune_backups()

        assert len(pruned) == 1
        # The pruned file's record should have pruned_at set
        pruned_rec = BackupRecord.objects.get(filename=pruned[0])
        assert pruned_rec.pruned_at is not None
        assert pruned_rec.status == "success"

    @override_settings(BACKUP_RETENTION=5)
    def test_prune_no_files_to_remove(self, db, tmp_path):
        """If fewer files than retention, nothing should be pruned."""
        from ..views import _prune_backups

        (tmp_path / "db-20260301-000000.sqlite3").write_bytes(b"x" * 100)

        with override_settings(BACKUP_DIR=str(tmp_path), BACKUP_RETENTION=5):
            pruned = _prune_backups()

        assert pruned == []

    def test_prune_keep_zero_is_disabled_not_delete_all(self, db, tmp_path):
        """Audit L8: keep<1 means retention disabled — it must NOT delete every
        backup (including the one just created)."""
        from ..views import _prune_backups

        for i in range(3):
            (tmp_path / f"db-20260301-00000{i}.sqlite3").write_bytes(b"x" * 100)

        with override_settings(BACKUP_DIR=str(tmp_path)):
            pruned = _prune_backups(keep=0)

        assert pruned == []
        assert len(list(tmp_path.glob("db-*.sqlite3"))) == 3


class TestBackupDbCommand:
    """Tests for the backup_db management command."""

    def test_records_skip_on_non_sqlite(self, db):
        """Audit L7: on a non-SQLite engine the command must record a failed
        BackupRecord (not silently no-op), so the dashboard isn't misread as
        healthy."""
        from unittest import mock

        from django.conf import settings
        from django.core.management import call_command

        before = BackupRecord.objects.count()
        with mock.patch.dict(
            settings.DATABASES["default"], {"ENGINE": "django.db.backends.postgresql"}
        ):
            call_command("backup_db")
        assert BackupRecord.objects.count() == before + 1
        rec = BackupRecord.objects.latest("id")
        assert rec.status == "failed"
        assert "only supports SQLite" in rec.error_message


class TestCreateDevSuperuser:
    """Tests for the create_dev_superuser command's production guard."""

    def test_refuses_when_not_debug(self, db):
        """Audit L3: must refuse to mint admin/admin when DEBUG=False."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        with override_settings(DEBUG=False):
            with pytest.raises(CommandError):
                call_command("create_dev_superuser")
        assert not get_user_model().objects.filter(username="admin").exists()

    def test_creates_in_debug(self, db, monkeypatch):
        from django.core.management import call_command

        # Hermetic: create_dev_superuser reads DEV_SUPERUSER_* via python-decouple
        # config(), which reads os.environ *before* the .env file. Pin them here so
        # the test doesn't depend on the developer's ambient .env (e.g. a custom
        # DEV_SUPERUSER_USERNAME would otherwise cause a false failure).
        monkeypatch.setenv("DEV_SUPERUSER_USERNAME", "admin")
        monkeypatch.setenv("DEV_SUPERUSER_PASSWORD", "admin")
        with override_settings(DEBUG=True):
            call_command("create_dev_superuser")
        assert get_user_model().objects.filter(username="admin", is_superuser=True).exists()


# ── View Permission Tests ────────────────────────────────────


class TestBackupViewPermissions:
    """Tests for backup view access control."""

    def test_backup_page_requires_login(self, client, db):
        response = client.get(reverse("smallstack:backups"))
        assert response.status_code == 302
        assert "/smallstack/accounts/login/" in response.url

    def test_backup_page_requires_staff(self, client, user):
        client.force_login(user)
        response = client.get(reverse("smallstack:backups"))
        assert response.status_code == 403

    def test_backup_page_accessible_by_superuser(self, client, superuser):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backups"))
        assert response.status_code == 200

    def test_backup_detail_requires_login(self, client, success_record):
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": success_record.pk}))
        assert response.status_code == 302

    def test_backup_detail_requires_staff(self, client, user, success_record):
        client.force_login(user)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": success_record.pk}))
        assert response.status_code == 403

    def test_backup_detail_accessible_by_superuser(self, client, superuser, success_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": success_record.pk}))
        assert response.status_code == 200

    def test_backup_list_has_breadcrumbs(self, client, superuser):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backups"))
        content = response.content.decode()
        assert "Home" in content
        assert "Backups" in content

    def test_backup_detail_has_breadcrumbs(self, client, superuser, success_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": success_record.pk}))
        content = response.content.decode()
        assert "Home" in content
        assert "Backups" in content
        assert f"#{success_record.pk}" in content

    def test_backup_detail_404_for_missing_record(self, client, superuser):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": 99999}))
        assert response.status_code == 404

    def test_stat_detail_requires_staff(self, client, user):
        client.force_login(user)
        response = client.get(reverse("smallstack:backup_stat_detail", kwargs={"stat": "success"}))
        assert response.status_code == 403

    def test_stat_detail_invalid_stat_404(self, client, superuser):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_stat_detail", kwargs={"stat": "bogus"}))
        assert response.status_code == 404

    def test_file_download_missing_file_404(self, client, superuser):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_file_download", kwargs={"filename": "nonexistent.sqlite3"}))
        assert response.status_code == 404


# ── View Context Tests ───────────────────────────────────────


class TestBackupPageContext:
    """Tests for BackupPageView context data."""

    def test_context_has_stats(self, client, superuser, success_record, failed_record, pruned_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backups"))
        ctx = response.context

        assert ctx["success_count"] == 1  # only non-pruned success
        assert ctx["failed_count"] == 1
        assert ctx["pruned_count"] == 1
        assert ctx["total_backups"] == 3

    def test_context_total_size_excludes_pruned(self, client, superuser, success_record, pruned_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backups"))
        ctx = response.context

        # Only the non-pruned success record's size
        assert ctx["total_backup_size"] == success_record.file_size


class TestBackupDetailContext:
    """Tests for BackupDetailView context data."""

    def test_success_record_has_created_event(self, client, superuser, success_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": success_record.pk}))
        events = response.context["events"]

        assert len(events) >= 1
        assert events[0]["label"] == "Backup created"
        assert events[0]["status"] == "success"

    def test_failed_record_has_error_event(self, client, superuser, failed_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": failed_record.pk}))
        events = response.context["events"]

        assert len(events) == 2
        assert events[1]["label"] == "Backup failed"
        assert events[1]["detail"] == "disk full"

    def test_pruned_record_has_pruned_event(self, client, superuser, pruned_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": pruned_record.pk}))
        events = response.context["events"]

        assert any(e["label"] == "File pruned" for e in events)

    def test_missing_file_has_warning_event(self, client, superuser, success_record):
        """A success record whose file is gone should show a warning."""
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_detail", kwargs={"pk": success_record.pk}))
        events = response.context["events"]

        assert any(e["label"] == "File missing" for e in events)


# ── Timezone Middleware Tests ────────────────────────────────


class TestTimezoneMiddleware:
    """Tests for TimezoneMiddleware timezone activation and caching."""

    def _get_middleware(self):
        return TimezoneMiddleware(lambda request: None)

    @override_settings(TIME_ZONE="America/New_York")
    def test_anonymous_user_gets_server_tz(self, db):
        """Anonymous users should use the server TIME_ZONE."""
        factory = RequestFactory()
        request = factory.get("/")
        request.user = type("AnonymousUser", (), {"is_authenticated": False})()

        self._get_middleware()(request)

        assert str(request._tz_server) == "America/New_York"
        assert str(request._tz_user) == "America/New_York"
        assert request._tz_differs is False

    @override_settings(TIME_ZONE="America/New_York")
    def test_user_without_tz_gets_server_tz(self, user):
        """Logged-in user with no timezone preference should use server TZ."""
        user.profile.timezone = ""
        user.profile.save()

        factory = RequestFactory()
        request = factory.get("/")
        request.user = user

        self._get_middleware()(request)

        assert str(request._tz_user) == "America/New_York"
        assert request._tz_differs is False

    @override_settings(TIME_ZONE="America/New_York")
    def test_user_with_tz_overrides_server(self, user):
        """User with timezone preference should override server TZ."""
        user.profile.timezone = "America/Los_Angeles"
        user.profile.save()

        factory = RequestFactory()
        request = factory.get("/")
        request.user = user

        self._get_middleware()(request)

        assert str(request._tz_user) == "America/Los_Angeles"
        assert str(request._tz_server) == "America/New_York"
        assert request._tz_differs is True

    @override_settings(TIME_ZONE="America/New_York")
    def test_user_matching_server_tz_no_diff(self, user):
        """User whose TZ matches server TZ should have _tz_differs=False."""
        user.profile.timezone = "America/New_York"
        user.profile.save()

        factory = RequestFactory()
        request = factory.get("/")
        request.user = user

        self._get_middleware()(request)

        assert request._tz_differs is False

    @override_settings(TIME_ZONE="America/New_York")
    def test_middleware_activates_timezone(self, user):
        """Middleware should call timezone.activate with the resolved TZ."""
        user.profile.timezone = "Europe/London"
        user.profile.save()

        factory = RequestFactory()
        request = factory.get("/")
        request.user = user
        seen = []

        def view(req):
            seen.append(str(timezone.get_current_timezone()))

        TimezoneMiddleware(view)(request)

        # Active while the request runs, and reset once it's done (eval 49):
        # the viewer's zone must not leak to what runs next on the thread.
        assert seen == ["Europe/London"]
        assert str(timezone.get_current_timezone()) == "America/New_York"


# ── Template Tag Tests ──────────────────────────────────────


class TestLocaltimeTooltipTag:
    """Tests for the {% localtime_tooltip %} template tag."""

    def _render(self, template_str, context_dict):
        template = Template(template_str)
        return template.render(Context(context_dict))

    def _make_request(self, user_tz, server_tz):
        """Create a mock request with cached TZ info (as middleware would set)."""
        request = RequestFactory().get("/")
        request._tz_server = zoneinfo.ZoneInfo(server_tz)
        request._tz_user = zoneinfo.ZoneInfo(user_tz)
        request._tz_differs = user_tz != server_tz
        request.user = type("AnonymousUser", (), {"is_authenticated": False})()
        return request

    @override_settings(TIME_ZONE="America/New_York")
    def test_same_tz_returns_plain_text(self):
        """When user TZ matches server TZ, output should be plain text."""
        request = self._make_request("America/New_York", "America/New_York")
        dt = datetime(2026, 6, 15, 18, 0, 0, tzinfo=dt_timezone.utc)
        output = self._render(
            '{% load theme_tags %}{% localtime_tooltip dt "M d, Y g:i A T" %}',
            {"dt": dt, "request": request},
        )
        assert "tz-tip" not in output
        assert "Jun" in output

    @override_settings(TIME_ZONE="America/New_York")
    def test_different_tz_returns_tooltip_span(self):
        """When user TZ differs from server, output should have tz-tip class."""
        request = self._make_request("America/Los_Angeles", "America/New_York")
        dt = datetime(2026, 6, 15, 18, 0, 0, tzinfo=dt_timezone.utc)
        output = self._render(
            '{% load theme_tags %}{% localtime_tooltip dt "M d, Y g:i A T" %}',
            {"dt": dt, "request": request},
        )
        assert 'class="tz-tip"' in output
        assert "data-tz-server=" in output
        assert "data-tz-utc=" in output

    @override_settings(TIME_ZONE="America/New_York")
    def test_tooltip_shows_correct_times(self):
        """Tooltip should show server time and UTC time."""
        request = self._make_request("America/Los_Angeles", "America/New_York")
        # June 15 18:00 UTC = 14:00 EDT (NY) = 11:00 AM PDT (LA)
        dt = datetime(2026, 6, 15, 18, 0, 0, tzinfo=dt_timezone.utc)
        output = self._render(
            '{% load theme_tags %}{% localtime_tooltip dt "M d, Y g:i A T" %}',
            {"dt": dt, "request": request},
        )
        assert "11:00 AM" in output  # user time (PDT)
        assert "Server:" in output
        assert "UTC:" in output

    @override_settings(TIME_ZONE="America/New_York")
    def test_none_datetime_returns_empty(self):
        """None datetime should return empty string."""
        request = self._make_request("America/New_York", "America/New_York")
        output = self._render(
            "{% load theme_tags %}{% localtime_tooltip dt %}",
            {"dt": None, "request": request},
        )
        assert output.strip() == ""


class TestUserLocaltimeFilter:
    """Tests for the |user_localtime template filter."""

    def test_authenticated_user_converts_to_user_tz(self, user):
        """Filter should convert to authenticated user's timezone."""
        user.profile.timezone = "America/New_York"
        user.profile.save()

        request = RequestFactory().get("/")
        request.user = user

        dt = datetime(2026, 6, 15, 18, 0, 0, tzinfo=dt_timezone.utc)

        # Activate user TZ (as middleware would) so |date renders correctly
        timezone.activate(zoneinfo.ZoneInfo("America/New_York"))
        try:
            template = Template('{% load theme_tags %}{{ dt|user_localtime:request|date:"H" }}')
            output = template.render(Context({"dt": dt, "request": request}))
            assert output.strip() == "14"  # 18 UTC - 4 = 14 EDT
        finally:
            timezone.deactivate()

    def test_anonymous_falls_back_to_server_tz(self, db):
        """Filter should fall back to TIME_ZONE for anonymous users."""
        request = RequestFactory().get("/")
        request.user = type("AnonymousUser", (), {"is_authenticated": False})()

        dt = datetime(2026, 1, 15, 18, 0, 0, tzinfo=dt_timezone.utc)

        # Activate server TZ (as middleware would for anonymous)
        timezone.activate(zoneinfo.ZoneInfo("America/New_York"))
        try:
            template = Template('{% load theme_tags %}{{ dt|user_localtime:request|date:"H" }}')
            output = template.render(Context({"dt": dt, "request": request}))
            assert output.strip() == "13"  # 18 UTC - 5 = 13 EST (January)
        finally:
            timezone.deactivate()

    def test_none_returns_none(self, db):
        """Filter should handle None gracefully."""
        request = RequestFactory().get("/")
        request.user = type("AnonymousUser", (), {"is_authenticated": False})()

        template = Template('{% load theme_tags %}{{ dt|user_localtime:request|default:"empty" }}')
        output = template.render(Context({"dt": None, "request": request}))
        assert "empty" in output


class TestStatCardAccessibility:
    """The clickable (drill-down) stat card must be a real, keyboard-operable
    control — not a <div onclick> (accessibility.md Anti-pattern 4). The static
    and link modes keep their non-button markup."""

    def _render(self, tag):
        return Template("{% load theme_tags %}" + tag).render(Context({}))

    def test_modal_card_is_a_button_with_accessible_name(self, db):
        html = self._render(
            '{% stat_card value=976 label="4XX Errors" title="Recent Requests" '
            'detail_url="website:home" %}'
        )
        assert "<button" in html
        assert 'type="button"' in html
        # Opens the dialog + announces itself as a menu-to-dialog trigger.
        assert 'aria-haspopup="dialog"' in html
        assert "aria-label=" in html
        assert "4XX Errors" in html and "976" in html
        # The trigger passes itself so focus can be restored on close.
        assert 'data-stat-modal="' in html and "onclick" not in html
        # No bare clickable <div> for the interactive card.
        assert "<div class=\"stat-card stat-card-clickable" not in html

    def test_static_card_is_not_a_button(self, db):
        html = self._render('{% stat_card value=12 label="Users" %}')
        assert "<button" not in html
        assert "stat-card-clickable" not in html
        assert "stat-card" in html

    def test_link_card_is_an_anchor(self, db):
        html = self._render('{% stat_card value=5 label="Endpoints" link_url="website:home" %}')
        assert "<a " in html and "href=" in html
        assert "<button" not in html


class TestSortableHeaderAccessibility:
    """CRUD sortable column headers must be keyboard-operable — the sort trigger
    is a real <button> inside <th scope="col" aria-sort>, not a bare hx-get <th>
    (accessibility.md Anti-pattern 4, twin of the stat-card fix)."""

    def _render_sortable_th(self, ordering="-name"):
        request = RequestFactory().get(f"/?ordering={ordering}")
        return Template(
            '{% load crud_tags %}{% sortable_th "name" "Name" target="#tab-content" %}'
        ).render(Context({"request": request}))

    def test_sortable_th_wraps_button_and_keeps_aria_sort(self, db):
        html = self._render_sortable_th("-name")
        assert 'scope="col"' in html
        assert 'aria-sort="descending"' in html  # -name → descending
        # The clickable trigger is a focusable <button>, not the bare <th>.
        assert '<button type="button" class="th-sort"' in html
        assert "hx-get=" in html and "hx-target=" in html
        assert "aria-label=" in html and "sort by Name" in html
        # hx-get must live on the button (keyboard-operable), not the <th>.
        th_open = html.split(">", 1)[0]
        assert "hx-get" not in th_open

    def test_sortable_th_unsorted_state(self, db):
        html = self._render_sortable_th("other")  # sorting a different field
        assert 'aria-sort="none"' in html
        assert "not sorted" in html  # accessible name conveys state


class TestCRUDFormAccessibility:
    """The default CRUD form (object_form.html) must give every field — including
    checkbox/boolean fields — a real associated <label for> (accessibility.md
    Rule 6). Previously boolean fields fell back to a bare <span>."""

    def test_boolean_field_gets_label_for(self, db):
        """A BooleanField renders <label for=id_enabled> associated with the
        checkbox — the label markup object_form.html now uses for every field."""
        from django import forms

        class DemoForm(forms.Form):
            name = forms.CharField()
            enabled = forms.BooleanField(required=False)

        html = Template(
            "{% for field in form %}"
            '<label for="{{ field.id_for_label }}">{{ field.label }}</label>{{ field }}'
            "{% endfor %}"
        ).render(Context({"form": DemoForm()}))
        assert 'id="id_enabled"' in html
        assert 'for="id_enabled"' in html
        assert "<span>Enabled</span>" not in html

    def test_object_form_template_has_no_bare_span_label(self):
        """Guard: the shared CRUD form template must not reintroduce the
        unassociated <span>{{ field.label }}</span> checkbox branch."""
        from django.template.loader import get_template

        src = get_template("smallstack/crud/object_form.html").template.source
        assert "<span>{{ field.label }}</span>" not in src
        # Both field types flow through a single <label for=...>.
        assert 'label for="{{ field.id_for_label }}"' in src


class TestBackupStatDetailView:
    """Tests for stat detail filtering."""

    def test_success_filter_excludes_pruned(self, client, superuser, success_record, pruned_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_stat_detail", kwargs={"stat": "success"}))
        records = response.context["records"]

        filenames = [r.filename for r in records]
        assert success_record.filename in filenames
        assert pruned_record.filename not in filenames

    def test_pruned_filter_includes_pruned(self, client, superuser, success_record, pruned_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_stat_detail", kwargs={"stat": "pruned"}))
        records = response.context["records"]

        filenames = [r.filename for r in records]
        assert pruned_record.filename in filenames
        assert success_record.filename not in filenames

    def test_failed_filter(self, client, superuser, failed_record, success_record):
        client.force_login(superuser)
        response = client.get(reverse("smallstack:backup_stat_detail", kwargs={"stat": "failed"}))
        records = response.context["records"]

        assert len(records) == 1
        assert records[0].status == "failed"


# ── Legal Pages & Cookie Banner Tests ─────────────────────


class TestLegalPages:
    """Tests for privacy policy and terms of service pages."""

    @pytest.mark.starter_content
    def test_privacy_page_loads(self, client, db):
        response = client.get("/privacy/")
        assert response.status_code == 200
        assert "Privacy Policy" in response.content.decode()

    @pytest.mark.starter_content
    def test_terms_page_loads(self, client, db):
        response = client.get("/terms/")
        assert response.status_code == 200
        assert "Terms of Service" in response.content.decode()

    def test_privacy_page_is_public(self, client, db):
        """Privacy page should not require login."""
        response = client.get("/privacy/")
        assert response.status_code == 200

    def test_invalid_legal_page_404s(self, client, db):
        """Non-existent legal page should 404."""

        # Try accessing via the view directly with a bad page name
        from django.test import RequestFactory

        from config.views import legal_page_view

        factory = RequestFactory()
        request = factory.get("/")
        request.user = type("AnonymousUser", (), {"is_authenticated": False})()

        with pytest.raises(Exception):
            legal_page_view(request, page="nonexistent-page")

    # The footer and the cookie banner are the framework's base template, read
    # from a page rendered on it rather than off "/", which a project may
    # redirect (main-review T1-2).

    @override_settings(BRAND_PRIVACY_URL="/privacy/", BRAND_TERMS_URL="/terms/")
    def test_footer_contains_legal_links(self, db):
        """Footer should contain privacy and terms links."""
        content = element(render_page(), "footer", "site-footer")
        assert 'href="/privacy/"' in content
        assert 'href="/terms/"' in content

    @override_settings(BRAND_PRIVACY_URL="", BRAND_TERMS_URL="")
    def test_footer_hides_links_when_disabled(self, db):
        """Footer should not show links when URLs are empty."""
        content = element(render_page(), "footer", "site-footer")
        assert "Privacy</a>" not in content
        assert "Terms</a>" not in content

    @override_settings(BRAND_COOKIE_BANNER=True)
    def test_cookie_banner_present(self, db):
        """Cookie banner should be in the page HTML."""
        assert has_element(render_page(), "form", "cookie-banner")

    def test_cookie_banner_is_shown_from_the_server(self, client, db):
        """Visible in the HTML, not revealed by script after the page has painted:
        a late reveal made the banner the page's largest contentful paint (PX-5)."""
        content = client.get(reverse("help:index")).content.decode()
        assert '<form id="cookie-banner" class="cookie-banner"' in content

    def test_cookie_banner_left_out_once_accepted(self, client, db):
        """Accept sets the cookie_consent cookie; the server then leaves the banner out."""
        client.cookies["cookie_consent"] = "accepted"
        content = client.get(reverse("help:index")).content.decode()
        assert "cookie-banner" not in content

    @override_settings(BRAND_COOKIE_BANNER=False)
    def test_cookie_banner_hidden_when_disabled(self, db):
        """Cookie banner should not render when disabled."""
        content = render_page()
        assert "site-footer" in content and "cookie-banner" not in content

    @pytest.mark.starter_content
    def test_signup_terms_notice(self, client, db):
        """Signup page should show terms notice."""
        from django.conf import settings

        # Self-guard: a downstream may disable signup (the page 404s). The
        # starter_content marker also covers this, but guarding here keeps the
        # test correct even when run without the marker filter.
        if not getattr(settings, "SMALLSTACK_SIGNUP_ENABLED", True):
            pytest.skip("signup disabled (SMALLSTACK_SIGNUP_ENABLED=False)")
        response = client.get("/smallstack/accounts/signup/")
        content = response.content.decode()
        assert "Terms of Service" in content
        assert "Privacy Policy" in content


# ── Topbar Navigation Tests ──────────────────────────────


class TestTopbarNav:
    """Tests for configurable topbar navigation."""

    def _make_request(self, path="/", user=None):
        factory = RequestFactory()
        request = factory.get(path)
        if user:
            request.user = user
        else:
            request.user = type("AnonymousUser", (), {"is_authenticated": False, "is_staff": False})()
        return request

    # The framework's top bar (smallstack/base.html), rendered rather than read
    # off "/": a project's home page may be its own, or a redirect (T1-2).

    def test_topbar_nav_renders(self, db):
        """Topbar nav should render with registered nav items."""
        assert has_element(render_page(), "nav", "topbar-nav-auto")

    @override_settings(
        SMALLSTACK_TOPBAR_NAV_ENABLED=True,
        SMALLSTACK_TOPBAR_NAV_ITEMS=[
            {"label": "Home", "url": "website:home"},
        ],
    )
    def test_enabled_with_items(self, db):
        """Topbar nav should render when enabled with items."""
        nav = element(render_page(), "nav", "topbar-nav")
        assert '<a href="/"' in nav and "Home" in nav

    def test_resolve_url_name(self, db):
        """URL names should be resolved via reverse()."""
        request = self._make_request("/")
        items = [{"label": "Home", "url": "website:home"}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 1
        assert resolved[0]["url"] == "/"
        assert resolved[0]["label"] == "Home"

    def test_resolve_absolute_path(self, db):
        """Absolute paths should pass through."""
        request = self._make_request("/")
        items = [{"label": "Docs", "url": "/docs/"}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 1
        assert resolved[0]["url"] == "/docs/"

    def test_resolve_external_url(self, db):
        """External URLs should pass through with external flag."""
        request = self._make_request("/")
        items = [{"label": "GitHub", "url": "https://github.com", "external": True}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 1
        assert resolved[0]["external"] is True
        assert resolved[0]["url"] == "https://github.com"

    def test_bad_url_name_skipped(self, db):
        """Items with unresolvable URL names should be silently skipped."""
        request = self._make_request("/")
        items = [{"label": "Bad", "url": "nonexistent:page"}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 0

    def test_active_state_exact_match(self, db):
        """Active state on exact path match."""
        request = self._make_request("/")
        items = [{"label": "Home", "url": "website:home"}]
        resolved = _resolve_nav_items(items, request)
        assert resolved[0]["active"] is True

    def test_active_state_prefix_match(self, db):
        """Active state on prefix path match."""
        request = self._make_request("/help/some-page/")
        items = [{"label": "Help", "url": "/help/"}]
        resolved = _resolve_nav_items(items, request)
        assert resolved[0]["active"] is True

    def test_inactive_state(self, db):
        """Items should not be active when path doesn't match."""
        request = self._make_request("/other/")
        items = [{"label": "Help", "url": "/help/"}]
        resolved = _resolve_nav_items(items, request)
        assert resolved[0]["active"] is False

    def test_submenu_rendering(self, db):
        """Submenu items should be resolved recursively."""
        request = self._make_request("/")
        items = [
            {
                "label": "More",
                "children": [
                    {"label": "Home", "url": "website:home"},
                    {"label": "Docs", "url": "/docs/"},
                ],
            }
        ]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 1
        assert "children" in resolved[0]
        assert len(resolved[0]["children"]) == 2

    def test_submenu_has_active_child(self, db):
        """Parent should have has_active_child when a child is active."""
        request = self._make_request("/")
        items = [
            {
                "label": "More",
                "children": [
                    {"label": "Home", "url": "website:home"},
                ],
            }
        ]
        resolved = _resolve_nav_items(items, request)
        assert resolved[0]["has_active_child"] is True

    def test_auth_required_filters_anonymous(self, db):
        """auth_required items should be hidden for anonymous users."""
        request = self._make_request("/")
        items = [{"label": "Dashboard", "url": "/dashboard/", "auth_required": True}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 0

    def test_auth_required_shows_for_authenticated(self, user):
        """auth_required items should show for authenticated users."""
        request = self._make_request("/")
        request.user = user
        items = [{"label": "Dashboard", "url": "/dashboard/", "auth_required": True}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 1

    def test_staff_required_filters_non_staff(self, user):
        """staff_required items should be hidden for non-staff users."""
        request = self._make_request("/")
        request.user = user
        items = [{"label": "Admin", "url": "/admin/", "staff_required": True}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 0

    def test_staff_required_shows_for_staff(self, staff_user):
        """staff_required items should show for staff users."""
        request = self._make_request("/")
        request.user = staff_user
        items = [{"label": "Admin", "url": "/admin/", "staff_required": True}]
        resolved = _resolve_nav_items(items, request)
        assert len(resolved) == 1

    @override_settings(
        SMALLSTACK_TOPBAR_NAV_ENABLED=True,
        SMALLSTACK_TOPBAR_NAV_ITEMS=[
            {"label": "GitHub", "url": "https://github.com", "external": True},
        ],
    )
    def test_external_link_attributes(self, client, db, django_user_model):
        """External links should have target=_blank and rel=noopener."""
        staff = django_user_model.objects.create_user(username="staff", password="testpass", is_staff=True)
        client.force_login(staff)
        response = client.get("/smallstack/")
        content = response.content.decode()
        assert 'target="_blank"' in content
        assert 'rel="noopener"' in content


# ── CRUDView Template Namespace Tests ────────────────────


class TestCRUDViewTemplateNames:
    """Tests that CRUDView template names use the crud/ subdirectory namespace."""

    def test_template_names_use_crud_namespace(self, db):
        """Template candidates should use {app}/crud/ to avoid collisions with public templates."""
        from apps.smallstack.crud import CRUDView

        class TestCRUD(CRUDView):
            model = User
            fields = ["username"]
            url_base = "test/users"

        for suffix in ("list", "detail", "form", "confirm_delete", "list_partial"):
            names = TestCRUD._get_template_names(suffix)
            assert names[0] == f"accounts/crud/user_{suffix}.html", (
                f"First candidate for '{suffix}' should be namespaced under crud/"
            )
            assert names[1] == f"smallstack/crud/object_{suffix}.html", (
                f"Second candidate for '{suffix}' should be the generic fallback"
            )

    def test_template_names_no_collision_with_public(self, db):
        """CRUD templates should NOT match {app}/{model}_{suffix}.html (the public pattern)."""
        from apps.smallstack.crud import CRUDView

        class TestCRUD(CRUDView):
            model = User
            fields = ["username"]
            url_base = "test/users"

        names = TestCRUD._get_template_names("detail")
        public_pattern = "accounts/user_detail.html"
        assert public_pattern not in names, "Public template pattern should not appear in CRUD template candidates"


# ── CRUDView non-editable field handling ─────────────────


class TestCRUDNonEditableFields:
    """A non-editable field (auto_now/auto_now_add) listed in `fields` must not
    crash the generated ModelForm — it 500'd /api/schema before the fix."""

    def test_make_form_class_excludes_non_editable(self, db):
        from apps.smallstack.crud import CRUDView
        from apps.smallstack.models import BackupRecord  # created_at = auto_now_add

        class BackupCRUD(CRUDView):
            model = BackupRecord
            fields = ["filename", "status", "created_at"]  # created_at is non-editable
            url_base = "test/backups"

        # Previously raised FieldError at class-build time; now it just drops it.
        form_class = BackupCRUD._make_form_class()
        form = form_class()
        assert "filename" in form.fields
        assert "status" in form.fields
        assert "created_at" not in form.fields  # non-editable → not a form input


# ── Transform Registry Tests ─────────────────────────────


class TestTransformRegistry:
    """Tests for the field transform registry."""

    def test_register_and_lookup(self):
        """Registering a transform should make it retrievable by name."""
        from apps.smallstack.transforms import FieldTransform, get, register

        class TestTransform(FieldTransform):
            name = "test_registry_lookup"

        t = TestTransform()
        register(t)
        assert get("test_registry_lookup") is t

    def test_lookup_missing_returns_none(self):
        """Looking up an unregistered name should return None."""
        from apps.smallstack.transforms import get

        assert get("nonexistent_transform_xyz") is None

    def test_override_registration(self):
        """Re-registering the same name should override."""
        from apps.smallstack.transforms import FieldTransform, get, register

        class First(FieldTransform):
            name = "test_override"
            marker = "first"

        class Second(FieldTransform):
            name = "test_override"
            marker = "second"

        register(First())
        register(Second())
        assert get("test_override").marker == "second"

    def test_builtin_preview_registered(self):
        """PreviewTransform should be registered at import time."""
        from apps.smallstack.transforms import get

        assert get("preview") is not None
        assert get("preview").has_expanded is True

    def test_builtin_localtime_registered(self):
        """LocaltimeTransform should be registered at import time."""
        from apps.smallstack.transforms import get

        assert get("localtime") is not None
        assert get("localtime").has_expanded is False


class TestPreviewTransform:
    """Tests for PreviewTransform inline and expanded rendering."""

    def _make_obj(self, **kwargs):
        return type("Obj", (), {"pk": 1, **kwargs})()

    def test_inline_short_text_passthrough(self):
        from apps.smallstack.transforms import get

        t = get("preview")
        result = t.inline("Short text", self._make_obj(), "bio", {})
        assert result == "Short text"

    def test_inline_long_text_truncates(self):
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD, get

        t = get("preview")
        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        result = str(t.inline(long_text, self._make_obj(), "bio", {}))
        assert "field-preview-trigger" in result
        assert "field-preview-more" in result

    def test_inline_safe_string_passthrough(self):
        from django.utils.safestring import mark_safe

        from apps.smallstack.transforms import get

        t = get("preview")
        safe_val = mark_safe("<b>safe</b>")
        result = t.inline(safe_val, self._make_obj(), "bio", {})
        assert result == safe_val

    def test_inline_with_url_base_has_hx_get(self):
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD, get

        t = get("preview")
        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        ctx = {"url_base": "manage/users"}
        result = str(t.inline(long_text, self._make_obj(), "description", ctx))
        assert "hx-get" in result

    def test_inline_link_field_skips_truncation(self):
        """PreviewTransform with is_link_field=True returns value unchanged."""
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD, get

        t = get("preview")
        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        result = t.inline(long_text, self._make_obj(), "name", {}, is_link_field=True)
        assert result == long_text

    def test_expanded_plain_text(self):
        from apps.smallstack.transforms import get

        t = get("preview")
        result = t.expanded("Hello world", self._make_obj(), "bio", {})
        assert result["detected_format"] == "text"
        assert result["raw_text"] == "Hello world"

    def test_expanded_json(self):
        from apps.smallstack.transforms import get

        t = get("preview")
        result = t.expanded({"key": "val"}, self._make_obj(), "config", {})
        assert result["detected_format"] == "json"
        assert result["json_html"]  # non-empty

    def test_expanded_markdown(self):
        from apps.smallstack.transforms import get

        t = get("preview")
        result = t.expanded("# Hello", self._make_obj(), "bio", {})
        assert result["detected_format"] == "markdown"


class TestLocaltimeTransform:
    """Tests for LocaltimeTransform wrapping localtime_tooltip."""

    def test_non_datetime_passthrough(self):
        from apps.smallstack.transforms import get

        t = get("localtime")
        result = t.inline("not a date", object(), "created_at", {})
        assert result == "not a date"

    def test_datetime_without_context_passthrough(self):
        from apps.smallstack.transforms import get

        t = get("localtime")
        dt = datetime(2026, 6, 15, 18, 0, 0, tzinfo=dt_timezone.utc)
        result = t.inline(dt, object(), "created_at", None)
        assert result == dt


# ── Field Value Rendering Tests ──────────────────────────


class TestFieldValueRendering:
    """Tests for _get_field_value with the transform-based pipeline.

    Default behavior: full text displayed, no truncation.
    Truncation happens via the "preview" transform (opt-in via field_transforms).
    """

    def _make_obj(self, **kwargs):
        """Create a simple namespace object with attributes."""
        return type("Obj", (), {"pk": 1, **kwargs})()

    def test_short_text_not_truncated(self):
        """Strings under the threshold should pass through unchanged."""
        from ..templatetags.crud_tags import _get_field_value

        obj = self._make_obj(name="Short text")
        result = _get_field_value(obj, "name", {})
        assert result == "Short text"
        assert "field-preview-trigger" not in str(result)

    def test_long_text_not_truncated_by_default(self):
        """Long text should NOT be truncated by default (opt-in model)."""
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD

        from ..templatetags.crud_tags import _get_field_value

        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        obj = self._make_obj(description=long_text)
        result = _get_field_value(obj, "description", {})
        assert result == long_text
        assert "field-preview-trigger" not in str(result)

    def test_long_text_truncated_with_preview_transform(self):
        """When field has 'preview' transform, text gets preview trigger."""
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD

        from ..templatetags.crud_tags import _get_field_value

        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        obj = self._make_obj(description=long_text)
        result = _get_field_value(obj, "description", {"description": "preview"})
        result_str = str(result)
        assert "field-preview-trigger" in result_str
        assert "field-preview-more" in result_str

    def test_long_text_with_preview_no_url_base(self):
        """Preview transform without url_base in context: truncation but no hx-get."""
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD

        from ..templatetags.crud_tags import _get_field_value

        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        obj = self._make_obj(description=long_text)
        result = _get_field_value(obj, "description", {"description": "preview"})
        result_str = str(result)
        assert "field-preview-trigger" in result_str
        assert "hx-get" not in result_str

    def test_callable_transform_compat(self):
        """Legacy callable formatters should still work via field_transforms."""
        from django.utils.safestring import mark_safe

        from ..templatetags.crud_tags import _get_field_value

        obj = self._make_obj(html="x" * 100)

        def formatter(val, o):
            return mark_safe(f"<b>{val[:10]}</b>")

        result = _get_field_value(obj, "html", {"html": formatter})
        assert "<b>" in str(result)
        assert "field-preview-trigger" not in str(result)

    def test_boolean_rendering(self):
        """Boolean values should display as check/dash."""
        from ..templatetags.crud_tags import _get_field_value

        obj = self._make_obj(is_active=True)
        result = _get_field_value(obj, "is_active", {})
        assert result == "\u2713"

    def test_none_rendering(self):
        """None values should display as dash."""
        from ..templatetags.crud_tags import _get_field_value

        obj = self._make_obj(notes=None)
        result = _get_field_value(obj, "notes", {})
        assert result == "\u2014"

    def test_dict_value_serialized_no_transform(self):
        """Dict values should be JSON-serialized but NOT truncated without transform."""
        from ..templatetags.crud_tags import _get_field_value

        obj = self._make_obj(config={"key": "value", "nested": {"a": 1, "b": 2, "c": 3}})
        result = _get_field_value(obj, "config", {})
        assert "field-preview-trigger" not in str(result)
        assert '"key"' in str(result)

    def test_dict_value_truncated_with_preview_transform(self):
        """Dict values should be truncated with preview transform."""
        from ..templatetags.crud_tags import _get_field_value

        obj = self._make_obj(config={"key": "value", "nested": {"a": 1, "b": 2, "c": 3}})
        result = _get_field_value(obj, "config", {"config": "preview"})
        assert "field-preview-trigger" in str(result)

    def test_truncated_text_is_html_escaped(self):
        """Truncated text should be HTML-escaped to prevent XSS."""
        from ..templatetags.crud_tags import _get_field_value

        xss_text = "x" * 40 + '<script>alert("xss")</script>' + "x" * 20
        obj = self._make_obj(note=xss_text)
        result = str(_get_field_value(obj, "note", {"note": "preview"}))
        assert "<script>" not in result
        assert "&lt;script&gt;" in result

    def test_markdown_preview_neutralizes_xss(self):
        """The field-preview markdown renderer must neutralize raw HTML, attribute
        injection, and dangerous URL schemes — the expanded view renders arbitrary
        (often user-supplied) field content, so it must not be a stored-XSS vector."""
        from apps.smallstack.transforms import _render_markdown_preview

        raw = str(_render_markdown_preview("<script>alert(1)</script>\n<img src=x onerror=alert(1)>"))
        assert "<script" not in raw  # no live script tag (escaped &lt;script is fine)
        assert "<img" not in raw  # no live img tag

        # attr_list must be disabled: {: onclick=...} stays literal text, never an <h1 onclick=...> attribute
        attr = str(_render_markdown_preview('# Heading {: onclick="alert(1)"}'))
        assert "<h1>" in attr and "<h1 " not in attr  # bare h1 → no injected attribute

        # dangerous URL schemes in link/image syntax must be blanked
        assert "javascript:" not in str(_render_markdown_preview("[x](javascript:alert(1))"))
        assert "javascript:" not in str(_render_markdown_preview("[x](java\tscript:alert(1))"))  # tab-hidden
        assert 'src="data:' not in str(_render_markdown_preview("![a](data:text/html;base64,PHN2Zz4=)"))
        # …but legitimate links/images survive
        assert 'href="https://example.com"' in str(_render_markdown_preview("[x](https://example.com)"))
        assert 'href="/foo"' in str(_render_markdown_preview("[x](/foo)"))

        # fenced code containing HTML is *single*-escaped (not double — guards the regression)
        code = str(_render_markdown_preview("```\n<div>a & b</div>\n```"))
        assert "&lt;div&gt;" in code and "&amp;lt;" not in code

        # legitimate structural markdown still renders
        assert "<h1" in str(_render_markdown_preview("# Heading"))
        assert "<table" in str(_render_markdown_preview("| a | b |\n|---|---|\n| 1 | 2 |"))

    def test_field_transform_tag_with_url_base(self):
        """{% field_transform %} with explicit url_base generates hx-get."""
        from apps.smallstack.transforms import TRUNCATE_THRESHOLD

        long_text = "x" * (TRUNCATE_THRESHOLD + 10)
        obj = self._make_obj(bio=long_text)
        template_str = '{% load crud_tags %}{% field_transform obj "bio" "preview" url_base="manage/users" %}'
        t = Template(template_str)
        ctx = Context({"obj": obj})
        result = t.render(ctx)
        assert "hx-get" in result
        assert "field-preview" in result


# ── Field Preview View Tests ────────────────────────────


class TestFieldPreviewView:
    """Tests for the server-side field preview endpoint.

    Security: only fields with has_expanded=True transforms are accessible.
    """

    @pytest.fixture
    def preview_staff(self, db):
        from django.contrib.auth.models import Permission

        user = User.objects.create_user(
            username="previewstaff",
            email="preview@example.com",
            password="testpass123",
            is_staff=True,
            first_name="A" * 60,
        )
        # The User Manager's pages are read with view_user (S2-1).
        user.user_permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="view_user"))
        return user

    def test_preview_returns_html(self, client, preview_staff):
        """Field preview endpoint should return HTML partial."""
        client.force_login(preview_staff)
        url = reverse(
            "manage/users-field-preview",
            kwargs={
                "pk": preview_staff.pk,
                "field_name": "first_name",
            },
        )
        response = client.get(url)
        assert response.status_code == 200
        content = response.content.decode()
        assert "field-preview-tab-content" in content
        assert "A" * 60 in content

    def test_preview_unlisted_field_returns_404(self, client, preview_staff):
        """Requesting a field without has_expanded transform should return 404."""
        client.force_login(preview_staff)
        url = reverse(
            "manage/users-field-preview",
            kwargs={
                "pk": preview_staff.pk,
                "field_name": "password",
            },
        )
        response = client.get(url)
        assert response.status_code == 404

    def test_preview_requires_auth(self, client, preview_staff):
        """Field preview endpoint should require authentication."""
        url = reverse(
            "manage/users-field-preview",
            kwargs={
                "pk": preview_staff.pk,
                "field_name": "first_name",
            },
        )
        response = client.get(url)
        # StaffRequiredMixin returns 302 or 403
        assert response.status_code in (302, 403)

    def test_preview_field_without_expanded_returns_404(self, client, preview_staff):
        """A field with a transform that has no expanded view should 404."""
        client.force_login(preview_staff)
        # "last_name" has "localtime" (has_expanded=False) in some configs,
        # but here it just has no transform at all — should 404
        url = reverse(
            "manage/users-field-preview",
            kwargs={
                "pk": preview_staff.pk,
                "field_name": "last_name",
            },
        )
        response = client.get(url)
        assert response.status_code == 404


class TestFormatDetection:
    """Tests for the _detect_format helper (now in transforms.py, re-exported from crud.py)."""

    def test_detect_json_object(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format('{"key": "value"}') == "json"

    def test_detect_json_array(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("[1, 2, 3]") == "json"

    def test_detect_invalid_json(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("{not json}") != "json"

    def test_detect_markdown_heading(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("# Hello World") == "markdown"

    def test_detect_markdown_bold(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("This is **bold** text") == "markdown"

    def test_detect_markdown_link(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("Click [here](https://example.com)") == "markdown"

    def test_detect_plain_text(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("Just plain text") == "text"

    def test_detect_empty_string(self):
        from apps.smallstack.transforms import _detect_format

        assert _detect_format("") == "text"

    def test_backward_compat_import_from_crud(self):
        """_detect_format should still be importable from crud.py."""
        from apps.smallstack.crud import _detect_format

        assert _detect_format('{"key": "value"}') == "json"


# ─── Pluggable monitor registry ──────────────────────────────────────


class TestMonitorsRegistry:
    @pytest.fixture
    def registry(self):
        """Snapshot + restore the module-level registry so tests don't leak state."""
        from apps.smallstack import monitors as m

        services, monitors, sources = dict(m._services), dict(m._monitors), list(m._monitor_sources)
        yield m
        m._services.clear()
        m._services.update(services)
        m._monitors.clear()
        m._monitors.update(monitors)
        m._monitor_sources[:] = sources

    def test_register_and_get_service(self, registry):
        registry.register_service(registry.Service(key="t_demo", title="Demo", order=5))
        assert registry.get_service("t_demo").title == "Demo"
        assert any(s.key == "t_demo" for s in registry.get_services())

    def test_register_and_filter_monitors_by_service(self, registry):
        registry.register_monitor(registry.Monitor(key="t_a", service="t_demo"))
        registry.register_monitor(registry.Monitor(key="t_b", service="other"))
        assert [m.key for m in registry.get_monitors("t_demo")] == ["t_a"]

    def test_dynamic_source_monitor(self, registry):
        registry.register_monitor_source(lambda: [registry.Monitor(key="t_dyn", service="t_demo")])
        assert registry.get_monitor("t_dyn") is not None

    def test_dynamic_source_overrides_code_monitor(self, registry):
        registry.register_monitor(registry.Monitor(key="t_x", service="s", title="code"))
        registry.register_monitor_source(lambda: [registry.Monitor(key="t_x", service="s", title="dynamic")])
        assert registry.get_monitor("t_x").title == "dynamic"

    def test_monitors_ordered_by_order_then_key(self, registry):
        registry.register_monitor(registry.Monitor(key="t_2", service="s", order=20))
        registry.register_monitor(registry.Monitor(key="t_1", service="s", order=10))
        ordered = [m.key for m in registry.get_monitors("s")]
        assert ordered.index("t_1") < ordered.index("t_2")

    def test_check_result_helpers(self, registry):
        up = registry.CheckResult.up(5, "fine")
        down = registry.CheckResult.down("bad", 3)
        assert up.ok and up.response_time_ms == 5 and up.note == "fine"
        assert (not down.ok) and down.response_time_ms == 3 and down.note == "bad"


class TestVisualizationsRegistry:
    @pytest.fixture
    def viz(self):
        from apps.smallstack import visualizations as v

        saved = dict(v._visualizations)
        yield v
        v._visualizations.clear()
        v._visualizations.update(saved)

    def test_register_and_order(self, viz):
        viz.register(viz.Visualization(key="t_v2", order=20))
        viz.register(viz.Visualization(key="t_v1", order=10))
        keys = [x.key for x in viz.get_visualizations()]
        assert keys.index("t_v1") < keys.index("t_v2")

    def test_public_only_filter(self, viz):
        viz.register(viz.Visualization(key="t_pub", public_safe=True))
        viz.register(viz.Visualization(key="t_priv", public_safe=False))
        public = [x.key for x in viz.get_visualizations(public_only=True)]
        assert "t_pub" in public
        assert "t_priv" not in public


class TestNavActivePrefix:
    """active_prefix marks an item active for any URL beneath it (the status-page fix)."""

    def test_active_prefix_matches_subpath(self):
        from django.contrib.auth.models import AnonymousUser

        from ..navigation import NavRegistry

        reg = NavRegistry()
        reg.register(
            section="admin",
            label="Status",
            url_name="heartbeat:status_overview",
            active_prefix="/smallstack/status/",
        )
        request = RequestFactory().get("/smallstack/status/monitor/site/")
        request.user = AnonymousUser()
        active = [i["label"] for g in reg.get_nav_items(request) for i in g["items"] if i["active"]]
        assert active == ["Status"]

    def test_without_active_prefix_no_subpath_match(self):
        from django.contrib.auth.models import AnonymousUser

        from ..navigation import NavRegistry

        reg = NavRegistry()
        reg.register(section="admin", label="Status", url_name="heartbeat:status_overview")
        request = RequestFactory().get("/smallstack/status/monitor/site/")
        request.user = AnonymousUser()
        active = [i["label"] for g in reg.get_nav_items(request) for i in g["items"] if i["active"]]
        assert active == []
