"""
URL configuration for smallstack project.
"""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from apps.heartbeat.views import (
    PublicMaintenanceCalendarView,
    PublicMaintenanceView,
    StatusPageView,
    heartbeat_ping,
    status_json,
)
from apps.help.views import llms_full_txt, llms_txt
from apps.mcp.urls import oauth_wellknown_urlpatterns
from apps.smallstack.api import (
    api_auth_logout,
    api_auth_me,
    api_auth_password,
    api_auth_password_requirements,
    api_auth_register,
    api_auth_token,
    api_auth_token_refresh,
    api_auth_user_deactivate,
    api_auth_user_detail,
    api_auth_user_password,
    api_auth_users,
    api_docs_redoc,
    api_docs_swagger,
    api_openapi_schema,
    api_schema,
)
from apps.smallstack.dashboard import api_widgets as api_dashboard_widgets
from apps.smallstack.sitemaps import robots_txt, sitemap
from apps.telemetry.api import (
    api_logger_capture,
    api_logger_config,
    api_logger_index,
    api_logger_loggers,
    api_logger_record_detail,
    api_logger_records,
)
from apps.webhooks.views import incoming_webhook, webhooks_tick

from .views import health_check, legal_page_view

urlpatterns = [
    # Project pages - customize these in apps/website/
    path("", include("apps.website.urls")),
    # SmallStack's demo pages (apps/showcase). Delete this line with the app.
    path("", include("apps.showcase.urls")),
    # All built-in SmallStack URLs (auth, profile, help, activity, heartbeat, backups, usermanager)
    path("smallstack/", include("apps.smallstack.site_urls")),
    # Public convenience aliases — downstream projects can change or remove these.
    # Auth aliases let /accounts/login/ work alongside the canonical /smallstack/accounts/login/.
    # Status serves directly (public, no login); others redirect to canonical URLs.
    path("accounts/login/", RedirectView.as_view(pattern_name="login", permanent=False), name="public_login"),
    path("accounts/logout/", RedirectView.as_view(pattern_name="logout", permanent=False), name="public_logout"),
    path("accounts/signup/", RedirectView.as_view(pattern_name="signup", permanent=False), name="public_signup"),
    path("status/", StatusPageView.as_view(), name="public_status"),
    path("status/maintenance/", PublicMaintenanceView.as_view(), name="public_maintenance"),
    path("status/maintenance/calendar/", PublicMaintenanceCalendarView.as_view(), name="public_maintenance_calendar"),
    path("status/json/", status_json, name="public_status_json"),
    path("profile/", include("apps.profile.urls")),
    path("help/", RedirectView.as_view(pattern_name="help:index", permanent=False), name="public_help"),
    # Admin
    path("admin/", admin.site.urls),
    # Legal pages (public)
    path("privacy/", legal_page_view, {"page": "privacy-policy"}, name="privacy_policy"),
    path("terms/", legal_page_view, {"page": "terms-of-service"}, name="terms_of_service"),
    # Heartbeat ping (localhost-only, used by cron instead of manage.py heartbeat)
    path("heartbeat/ping/", heartbeat_ping, name="heartbeat_ping"),
    # Webhooks: PUBLIC inbound receiver + localhost-only delivery tick. These are
    # deliberately outside /smallstack/ (no staff auth) — the receiver is called
    # by external systems; the tick is IP-gated to localhost.
    path("webhooks/in/<slug:slug>/", incoming_webhook, name="webhooks_incoming"),
    path("webhooks/tick/", webhooks_tick, name="webhooks_tick"),
    # Blog: PUBLIC reading surface at /blog/ (index, per-blog pages, permalinks,
    # and an anonymous JSON read API). The authoring console is separate, under
    # /smallstack/blog/. Gated per-view by public_surface_enabled() — which
    # honours BOTH SMALLSTACK_BLOG_ENABLED and SMALLSTACK_BLOG_PUBLIC_ENABLED —
    # so a disabled surface 404s rather than breaking every {% url %} that names
    # it. Mounting unconditionally and gating in the view is deliberate; it used
    # to mean the master switch never reached these routes, which is a bug the
    # gate function now owns rather than the URLConf.
    path("blog/", include("apps.blog.public_urls")),
    # The author's own studio — login-gated, owner-scoped. Separate from the
    # system blog manager under /smallstack/blog/.
    path("my/blogs/", include("apps.blog.studio_urls")),
    # Feeds: PUBLIC RSS/Atom publish surface at /feed/<slug>.rss (+ .atom).
    # Per-feed access is enforced in the view (anonymous feeds are public;
    # authenticated/staff feeds accept a session or an API token).
    path("feed/", include("apps.feeds.urls")),
    # Utility routes
    path("health/", health_check, name="health_check"),
    # Agent-readable documentation index (https://llmstxt.org): what the help
    # system publishes, as Markdown links, plus the full concatenation.
    path("llms.txt", llms_txt, name="llms_txt"),
    path("llms-full.txt", llms_full_txt, name="llms_full_txt"),
    # robots.txt (static/robots.txt plus a Sitemap: line) and the sitemap of the
    # public pages; SMALLSTACK_SITEMAP_ENABLED turns the sitemap off.
    path("robots.txt", robots_txt, name="robots_txt"),
    path("sitemap.xml", sitemap, name="sitemap"),
]

# REST API surface — gated by SMALLSTACK_API_ENABLED. Off ⇒ no /api/* routes at all
# (and CRUDView.get_urls skips per-model endpoints, so the registry stays empty).
if getattr(settings, "SMALLSTACK_API_ENABLED", True):
    urlpatterns += [
        # API schema (no auth required)
        path("api/schema/", api_schema, name="api-schema"),
        path("api/schema/openapi.json", api_openapi_schema, name="api-openapi-schema"),
        path("api/docs/", api_docs_swagger, name="api-docs"),
        path("api/redoc/", api_docs_redoc, name="api-redoc"),
        # API auth
        path("api/auth/token/", api_auth_token, name="api-auth-token"),
        path("api/auth/token/refresh/", api_auth_token_refresh, name="api-auth-token-refresh"),
        path("api/auth/register/", api_auth_register, name="api-auth-register"),
        path("api/auth/me/", api_auth_me, name="api-auth-me"),
        path("api/auth/password/", api_auth_password, name="api-auth-password"),
        path("api/auth/password-requirements/", api_auth_password_requirements, name="api-auth-password-requirements"),
        path("api/auth/users/<int:user_id>/password/", api_auth_user_password, name="api-auth-user-password"),
        path("api/auth/users/<int:user_id>/deactivate/", api_auth_user_deactivate, name="api-auth-user-deactivate"),
        path("api/auth/users/", api_auth_users, name="api-auth-users"),
        path("api/auth/users/<int:user_id>/", api_auth_user_detail, name="api-auth-user-detail"),
        path("api/auth/logout/", api_auth_logout, name="api-auth-logout"),
        # API dashboard
        path("api/dashboard/widgets/", api_dashboard_widgets, name="api-dashboard-widgets"),
        # Logger API — read-only access to captured log records, so a script or
        # an agent can resolve an X-Request-ID to the lines that explain it
        # without a browser session. The human surface is /smallstack/logs/.
        path("api/logger/", api_logger_index, name="api-logger-index"),
        path("api/logger/records/", api_logger_records, name="api-logger-records"),
        path("api/logger/records/<int:record_id>/", api_logger_record_detail,
             name="api-logger-record-detail"),
        path("api/logger/capture/", api_logger_capture, name="api-logger-capture"),
        path("api/logger/config/", api_logger_config, name="api-logger-config"),
        path("api/logger/loggers/", api_logger_loggers, name="api-logger-loggers"),
    ]

# MCP surface — gated by SMALLSTACK_MCP_ENABLED. Off ⇒ no /mcp endpoint, OAuth, or
# discovery routes (and apps/mcp/apps.py skips all tool/nav/monitor registration).
if getattr(settings, "SMALLSTACK_MCP_ENABLED", True):
    urlpatterns += [
        # MCP (Model Context Protocol) — JSON-RPC + OAuth surface
        path("", include("apps.mcp.urls")),
        # MCP well-known discovery endpoints mounted at the root
        *oauth_wellknown_urlpatterns,
    ]

# Preview error pages in development
if settings.DEBUG:
    from django.views.defaults import bad_request, page_not_found, server_error

    from apps.smallstack.error_views import permission_denied
    from apps.smallstack.exceptions import Refusal

    urlpatterns += [
        path("_error/400/", bad_request, {"exception": Exception("preview")}),
        path("_error/403/", permission_denied, {"exception": Exception("preview")}),
        path("_error/403-refusal/", permission_denied, {"exception": Refusal("You lack the preview permission.")}),
        path("_error/404/", page_not_found, {"exception": Exception("preview")}),
        path("_error/500/", server_error),
    ]

# Serve media files (dev and production) — except the access-controlled
# subtrees in SMALLSTACK_PRIVATE_MEDIA_PREFIXES (runbook files), which only
# their own permission-checked views may read. See apps/smallstack/media.py.
# Note: for high-traffic sites, use nginx or cloud storage (S3) instead — and
# carry the same private-prefix exclusion into that config.
if settings.MEDIA_URL.startswith("/"):
    from django.urls import re_path

    from apps.smallstack.media import public_media_serve

    urlpatterns += [
        re_path(
            r"^%s(?P<path>.*)$" % settings.MEDIA_URL.lstrip("/"),
            public_media_serve,
        ),
    ]

# The browser 403 shows SmallStack's own refusal message (a Refusal), never other
# exception text. See apps/smallstack/error_views.py.
handler403 = "apps.smallstack.error_views.permission_denied"
