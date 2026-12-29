"""
Base Django settings for smallstack project.
"""

import secrets
from pathlib import Path

import decouple
from decouple import Config, RepositoryEmpty, RepositoryEnv

from ._sqlite import SQLiteConnection

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Scope python-decouple to *this project's* .env BEFORE anything else
# imports from it. The default ``from decouple import config`` walks UP
# the filesystem looking for an .env file, which silently picks up
# parent-directory .env files in nested-project workspaces (a
# sandbox/.env shadowing the project's own defaults was the round-2
# audit's environmental finding). Binding to BASE_DIR / ".env" keeps
# each project's secrets local. Environment variables still take
# precedence — that's the decouple contract.
#
# We monkey-patch ``decouple.config`` so every subsequent
# ``from decouple import config`` (in smallstack.py, development.py,
# production.py, etc.) picks up the scoped version automatically — no
# need to change four call sites.
_PROJECT_ENV = BASE_DIR / ".env"
config = Config(RepositoryEnv(str(_PROJECT_ENV)) if _PROJECT_ENV.exists() else RepositoryEmpty())
decouple.config = config

# SmallStack app-level settings (branding, feature flags, sidebar, etc.)
# Edit config/settings/smallstack.py to customize your instance.
from config.settings.smallstack import *  # noqa: E402, F401, F403

# SECURITY WARNING: keep the secret key used in production secret!
# In development, auto-generates a random key so devs never need to configure one.
# In production, docker-entrypoint.sh generates and persists a key to the data volume,
# or you can set SECRET_KEY explicitly via environment variable or .kamal/secrets.
SECRET_KEY = config("SECRET_KEY", default=secrets.token_urlsafe(50))

# Application definition
INSTALLED_APPS = [
    # Custom apps - must be before django.contrib.admin for template overrides
    "apps.accounts",
    "apps.smallstack",
    "apps.profile",
    "apps.help",
    "apps.tasks",
    "apps.activity",
    "apps.telemetry",  # Telemetry: DB-backed log capture + time-boxed capture windows
    "apps.heartbeat",
    "apps.usermanager",
    "apps.access",  # Access: who may do what, every change recorded, least-privilege findings, periodic access reviews
    "apps.website",  # Project-specific pages (customize freely)
    "apps.showcase",  # SmallStack's demo pages (about, starter, search…). Delete it, here and in config/urls.py
    "apps.mcp",  # Model Context Protocol server for AI clients
    "apps.tokenmgr",  # User-facing UI for API token management
    "apps.api",  # API admin: /smallstack/api/ health + activity + threat panel
    "apps.search",  # Search: FTS5/PG-FTS + per-CRUDView opt-in + MCP search tools
    "apps.datasets",  # Datasets: @dataset querysets → typed rows/columns + opt-in API/MCP
    "apps.runbook",  # Runbook: versioned markdown documents (label: smallstack_runbook)
    "apps.scheduler",  # Scheduler: DB-backed recurring jobs over django.tasks
    "apps.webhooks",  # Webhooks: outbound event delivery + inbound receivers
    "apps.notifications",  # Notifications: in-app bell/inbox primitive (label: smallstack_notifications)
    "apps.approvals",  # Approvals: side-car human-approval gate (label: smallstack_approvals)
    "apps.feeds",  # Feeds: curated RSS/Atom publish (register_feed) + consume (collector)
    "apps.blog",  # Blog: markdown posts + per-blog feeds + newsletter (label: smallstack_blog)
    "apps.calendar",  # Calendar: datasets with a date axis on one grid + saved views (label: smallstack_calendar)
    "apps.dashboards",  # Dashboards: metrics (stored filters), dashboards, reports (label: smallstack_dashboards)
    # (Approvals scenario demos are appended below, only when present.)
    # Django built-in apps
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",  # /sitemap.xml (apps.smallstack.sitemaps)
    # Explorer must come after django.contrib.admin (discovers admin-registered models)
    "apps.explorer",
    # Third-party apps
    "django_extensions",
    "django_tasks_db",
    "django_filters",
    "corsheaders",
    "axes",
]

# Background Tasks configuration
# Uses DatabaseBackend for persistent task storage
# Run workers with: python manage.py db_worker
TASKS = {
    "default": {
        "BACKEND": "django_tasks_db.DatabaseBackend",
        # "webhooks" carries outbound deliveries so their own worker can drain
        # them (docker-entrypoint.sh starts one); see webhooks.services.delivery_queue.
        "QUEUES": ["default", "email", "webhooks"],
    }
}

MIDDLEWARE = [
    # First: answer /health/ before Host validation so proxy/LB health checks
    # (unpredictable container-IP Host) succeed without ALLOWED_HOSTS=*.
    "apps.smallstack.middleware.HealthCheckMiddleware",
    "apps.smallstack.middleware.RequestIDMiddleware",
    # A NUL character in the path, a query parameter, a form field or a JSON
    # body is refused with a 400 before any view, the session or axes reads it:
    # Postgres can't store one (apps/smallstack/nul_guard.py, evaluation 56 P1-1).
    "apps.smallstack.nul_guard.NulRefusalMiddleware",
    # A ValidationError or DataError that reaches the top of a request (a value
    # the database can't store, from a write that skipped a form) is a 400,
    # never a 500 with the database's message (apps/smallstack/storable.py).
    "apps.smallstack.storable.UnstorableValueMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Permissions-Policy (SMALLSTACK_PERMISSIONS_POLICY) on every response.
    "apps.smallstack.middleware.PermissionsPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Gzips HTML/JSON (kamal-proxy doesn't compress). Below WhiteNoise, which
    # serves static files pre-compressed and never reaches it; above everything
    # that reads or rewrites a response body. BREACH: Django masks the CSRF
    # token per response and pads gzip output with random bytes (4.2+).
    # Django's GZipMiddleware, minus file downloads and compressed formats.
    "apps.smallstack.middleware.CompressionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    # Every JSON error response in one envelope, {"error": {"code", "message"}}
    # (apps/smallstack/error_envelope.py). Below the compression middleware,
    # which must see the rewritten body.
    "apps.smallstack.error_envelope.ErrorEnvelopeMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # A superuser viewing the site as another account: swaps request.user for
    # that account, keeping the admin on request.real_user (apps.access.view_as).
    "apps.access.view_as.ViewAsMiddleware",
    # Names the signed-in user as the actor of any access change made in the
    # request (apps.access records them from model signals, which carry no request).
    "apps.access.context.ActorMiddleware",
    "apps.smallstack.middleware.TimezoneMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "apps.smallstack.middleware.HtmxLoginRedirectMiddleware",
    "apps.activity.middleware.ActivityMiddleware",
    # ...and keeps that view read-only: refuses changing requests, rolls back
    # the rest. After ActivityMiddleware, so the request log entry is kept.
    "apps.access.view_as.ViewAsReadOnlyMiddleware",
    # Retires a notification only once its target actually opened (2xx), so a
    # click that 403s doesn't consume the unread badge.
    "apps.notifications.middleware.NotificationReadOnArrivalMiddleware",
    "axes.middleware.AxesMiddleware",
    "csp.middleware.CSPMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.smallstack.context_processors.branding",
                "apps.notifications.context_processors.notifications",
                "apps.runbook.context_processors.runbook_settings",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Custom user model
AUTH_USER_MODEL = "accounts.User"

# Authentication backends (axes must be first for rate limiting)
AUTHENTICATION_BACKENDS = [
    # Axes must stay first so brute-force protection wraps every attempt.
    "axes.backends.AxesStandaloneBackend",
    # Allow signing in with username OR email. Remove this line to require
    # username-only login.
    "apps.accounts.backends.EmailOrUsernameBackend",
    "django.contrib.auth.backends.ModelBackend",
]

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# Authentication settings
LOGIN_URL = "/smallstack/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# Internationalization
LANGUAGE_CODE = "en-us"
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# WhiteNoise configuration
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# Media files
MEDIA_URL = "/media/"
MEDIA_ROOT = config("MEDIA_ROOT", default=str(BASE_DIR / "media"))

# SQLite Performance Tuning
# Applied to all SQLite connections in dev and production.
# WAL mode enables concurrent reads during writes.
# IMMEDIATE transactions prevent "database is locked" errors.
# The factory retries the one-time switch to WAL when two connections open a
# brand-new database file at once (see _sqlite.py).
# See: https://blog.pecar.me/sqlite-django-config
SQLITE_OPTIONS = {
    "transaction_mode": "IMMEDIATE",
    "timeout": 5,
    "factory": SQLiteConnection,
    "init_command": (
        "PRAGMA journal_mode=WAL;"
        "PRAGMA synchronous=NORMAL;"
        "PRAGMA temp_store=MEMORY;"
        "PRAGMA mmap_size=134217728;"
        "PRAGMA journal_size_limit=27103364;"
        "PRAGMA cache_size=2000;"
    ),
}

# Cookie SameSite — pinned explicitly (these are Django's defaults) so a
# downstream enabling cross-origin SPA access doesn't weaken them unknowingly.
# The MCP OAuth consent POST and every session-authenticated form rely on it
# alongside CSRF tokens. Don't set "None" without understanding that trade.
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# Content Security Policy (django-csp)
# Styles, fonts, and images allow "https:" so CDN frameworks (Bootstrap, Tailwind,
# Google Fonts, etc.) work out of the box. Scripts are restricted to 'self' with NO
# 'unsafe-inline' — that's where XSS risk lives, and it's what makes an injected
# <script> or onclick="…" inert. SmallStack's templates carry no inline script: behaviour
# is data- attributes handled by static JS (docs/skills/templates.md), server values ride
# on data- attributes or JSON data blocks. Keep your own templates that way, or this
# policy blocks them (the browser console names the blocked line). Loosen script-src
# only for a specific third-party origin you trust (analytics, widgets).
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": ["'self'"],
        "script-src": ["'self'"],
        "style-src": ["'self'", "'unsafe-inline'", "https:"],
        "img-src": ["'self'", "data:", "https:"],
        "font-src": ["'self'", "https:", "data:"],
        "connect-src": ["'self'"],
        "frame-ancestors": ["'none'"],
        "form-action": ["'self'"],
        # Strict directives that cost nothing here (no inline-script trade-off):
        # block <base> tag hijacking and <object>/<embed> plugin injection.
        "base-uri": ["'self'"],
        "object-src": ["'none'"],
    }
}

# Permissions-Policy header (apps.smallstack.middleware.PermissionsPolicyMiddleware):
# turns off powerful browser features SmallStack never uses, so an injected or
# third-party script can't ask for them. Fullscreen and clipboard stay allowed
# (the dashboard playlist and copy buttons use them). Allow one for your own
# feature, e.g. "geolocation=(self)"; blank sends no header.
SMALLSTACK_PERMISSIONS_POLICY = config(
    "SMALLSTACK_PERMISSIONS_POLICY",
    default="accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
    "microphone=(), payment=(), usb=()",
)

# CORS (django-cors-headers)
# By default, no cross-origin requests are allowed. To enable a frontend on a
# different origin (e.g., React dev server), set CORS_ALLOWED_ORIGINS in .env:
#   CORS_ALLOWED_ORIGINS=http://localhost:3000,http://localhost:5173
CORS_ALLOWED_ORIGINS = config(
    "CORS_ALLOWED_ORIGINS",
    default="",
    cast=lambda v: [s.strip() for s in v.split(",") if s.strip()] if v else [],
)
CORS_ALLOW_HEADERS = [
    "accept",
    "authorization",
    "content-type",
    "origin",
    "x-requested-with",
]
# Response headers a cross-origin JS client is allowed to *read* (a different
# list from CORS_ALLOW_HEADERS above, which is what the browser may *send*).
# Per the Fetch spec, only the CORS-safelisted response headers (Cache-Control,
# Content-Language, Content-Type, Expires, Last-Modified, Pragma) are visible
# to response.headers.get(...) across origins unless explicitly listed here.
# X-Request-ID (RequestIDMiddleware) is the one custom header SmallStack sets
# on every response and the one a frontend legitimately needs to read — e.g.
# to surface "your request ID for support" in its own error UI. There are no
# pagination headers to add here: paginated endpoints put page/count metadata
# in the JSON body, not in response headers.
CORS_EXPOSE_HEADERS = ["X-Request-ID"]

# Default primary key field type
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
