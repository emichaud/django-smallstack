"""The site's URLs plus Group in Explorer, as EXPLORER_DISCOVER_ALL (development
settings) or a project listing Group puts it there: Django admin's GroupAdmin,
served at /smallstack/explorer/auth/group/."""

from django.contrib import admin
from django.contrib.auth.models import Group
from django.urls import include, path

from apps.explorer.registry import ExplorerSite
from config.urls import urlpatterns as site_urlpatterns

site = ExplorerSite()
site.register(Group, type(admin.site._registry[Group]), group="Auth")
site.build_crud_classes()

urlpatterns = [path("smallstack/", include(site.get_url_patterns())), *site_urlpatterns]
