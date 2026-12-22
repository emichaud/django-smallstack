"""The site's URLs plus LogRecord in Explorer, as EXPLORER_DISCOVER_ALL
(development settings) puts it there: Django admin's LogRecordAdmin, served at
/smallstack/explorer/telemetry/logrecord/."""

from django.contrib import admin
from django.urls import include, path

from apps.explorer.registry import ExplorerSite
from apps.telemetry.models import LogRecord
from config.urls import urlpatterns as site_urlpatterns

site = ExplorerSite()
site.register(LogRecord, type(admin.site._registry[LogRecord]), group="Telemetry")
site.build_crud_classes()

urlpatterns = [path("smallstack/", include(site.get_url_patterns())), *site_urlpatterns]
