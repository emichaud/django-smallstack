"""
All built-in SmallStack URLs, aggregated in one place.

Include in config/urls.py with: path("", include("apps.smallstack.site_urls"))

A downstream project can wrap with a prefix if desired:
    path("tools/", include("apps.smallstack.site_urls"))
"""

from django.conf import settings
from django.urls import include, path

from apps.accounts.views import LoggedPasswordResetConfirmView, LoggedPasswordResetView, SignupView
from apps.smallstack.views import LayoutPreviewView, NavGuideView, SmallStackDashboardView, cookie_consent

urlpatterns = [
    # Dashboard (staff-only landing page)
    path("", SmallStackDashboardView.as_view(), name="smallstack_dashboard"),
    # The cookie banner's Accept when JavaScript is off (public, POST)
    path("cookie-consent/", cookie_consent, name="cookie_consent"),
    # Layout preview (staff-only)
    path("layouts/", LayoutPreviewView.as_view(), name="layout_preview"),
    # Navigation guide (staff-only)
    path("nav-guide/", NavGuideView.as_view(), name="nav_guide"),
    # Authentication. Override password_reset BEFORE the stock auth-urls
    # include so reset emails get the branded HTML alternative and the real
    # SITE_NAME (otherwise django.contrib.auth sends plain-text only and signs
    # off with the raw request host, since contrib.sites isn't installed).
    path(
        "accounts/password_reset/",
        LoggedPasswordResetView.as_view(
            html_email_template_name="registration/password_reset_email_html.html",
            subject_template_name="registration/password_reset_subject.txt",
            extra_email_context={
                "site_name": getattr(settings, "SITE_NAME", "SmallStack"),
                "brand_name": getattr(settings, "BRAND_NAME", "SmallStack"),
                "brand_accent": getattr(settings, "BRAND_EMAIL_ACCENT", "#10b981"),
            },
        ),
        name="password_reset",
    ),
    # Before the stock include too: the same view, plus a log line on success.
    path(
        "accounts/reset/<uidb64>/<token>/",
        LoggedPasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path("accounts/", include("django.contrib.auth.urls")),
    path("accounts/signup/", SignupView.as_view(), name="signup"),
    path("accounts/", include("apps.accounts.urls")),
    # Help/Documentation
    path("help/", include("apps.help.urls")),
    # Activity tracking
    path("activity/", include("apps.activity.urls")),
    # Logs — captured log records + capture-window controls (staff-only)
    path("logs/", include("apps.telemetry.urls")),
    # Heartbeat / Status
    path("", include("apps.heartbeat.urls")),
    # Backups (staff-only)
    path("backups/", include("apps.smallstack.urls")),
    # User Manager (staff-only)
    path("", include("apps.usermanager.urls")),
    path("access/", include("apps.access.urls")),
    path("", include("apps.access.api_urls")),  # /smallstack/api/access/…
    # Model Explorer (staff-only)
    path("", include("apps.explorer.urls")),
    # MCP admin pages (staff-only) — Health, Tools, Activity
    path("mcp/", include("apps.mcp.admin_urls")),
    # API admin pages (staff-only) — Health, Activity + threat panel
    path("api/", include("apps.api.admin_urls")),
    # Search — global keyword search page + omnibar JSON endpoint
    path("search/", include("apps.search.urls")),
    # Datasets — filtered querysets as typed rows/columns (opt-in REST)
    path("datasets/", include("apps.datasets.urls")),
    # Runbook — versioned markdown documents (namespace "runbook")
    path("runbook/", include("apps.runbook.urls")),
    # Scheduler — recurring background jobs (bare names, "scheduler/" prefix)
    path("", include("apps.scheduler.urls")),
    # Webhooks — outbound endpoints + inbound receivers (bare names, "webhooks/" prefix)
    path("", include("apps.webhooks.urls")),
    # Token manager (self-service + staff) — list, mint, reveal, revoke
    path("", include("apps.tokenmgr.urls")),
]

# Master switches mount their app's URLs, following the SMALLSTACK_MCP_ENABLED
# precedent in config/urls.py. Without this, setting the switch off left every
# endpoint live — including the decide POST — while silently killing only the
# notification/email fan-out, which is strictly worse than no switch.
if getattr(settings, "SMALLSTACK_NOTIFICATIONS_ENABLED", True):
    # Notifications — the in-app bell/inbox (all authenticated users)
    urlpatterns += [path("notifications/", include("apps.notifications.urls"))]

if getattr(settings, "SMALLSTACK_APPROVALS_ENABLED", True):
    # Approvals — the side-car human-approval gate (queue + console + REST)
    urlpatterns += [path("", include("apps.approvals.urls"))]

if getattr(settings, "SMALLSTACK_BLOG_ENABLED", True):
    # Blog — the authoring console (bare names, "blog/" prefix). The public
    # reading surface is mounted separately at /blog/ in config/urls.py.
    urlpatterns += [path("", include("apps.blog.urls"))]

if getattr(settings, "SMALLSTACK_CALENDAR_ENABLED", True):
    # Calendar — the merged month grid + saved views + events API (bare names, "calendar/" prefix)
    urlpatterns += [path("", include("apps.calendar.urls"))]

if getattr(settings, "SMALLSTACK_DASHBOARDS_ENABLED", True):
    # Dashboards — metrics, grid dashboards and KPI reports (bare names, "dashboards/" prefix)
    urlpatterns += [path("", include("apps.dashboards.urls"))]
