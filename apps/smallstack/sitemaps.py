"""``/sitemap.xml``: the pages an anonymous visitor can read, and ``/robots.txt``.

The home page, the status page, the legal pages, every help page and the live
posts of public blogs. Off with ``SMALLSTACK_SITEMAP_ENABLED = False`` (then
``/sitemap.xml`` is a 404 and robots.txt has no ``Sitemap:`` line). A project
adds its own public pages by extending ``SITEMAPS`` (see docs/skills/settings.md).
"""

from __future__ import annotations

from typing import Any

from django.apps import apps
from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.contrib.sitemaps.views import sitemap as sitemap_view
from django.contrib.staticfiles import finders
from django.http import Http404, HttpRequest, HttpResponse
from django.urls import NoReverseMatch, reverse


def sitemap_enabled() -> bool:
    return getattr(settings, "SMALLSTACK_SITEMAP_ENABLED", True)


class PublicPagesSitemap(Sitemap):
    """The fixed public pages: those whose route exists."""

    names = ("website:home", "public_status", "privacy_policy", "terms_of_service")

    def items(self) -> list[str]:
        found = []
        for name in self.names:
            try:
                reverse(name)
            except NoReverseMatch:
                continue
            found.append(name)
        return found

    def location(self, item: str) -> str:
        return reverse(item)


class HelpSitemap(Sitemap):
    """Every help page (the same list as ``/llms.txt``)."""

    def items(self) -> list[str]:
        from apps.help.utils import _resolve_help_url, get_all_sections

        urls = [_resolve_help_url(p["slug"], p.get("section", "")) for s in get_all_sections() for p in s["pages"]]
        return [u for u in urls if u]

    def location(self, item: str) -> str:
        return item


class BlogPostSitemap(Sitemap):
    """Live posts in public blogs, while the public blog is served."""

    def items(self) -> Any:
        if not apps.is_installed("apps.blog"):
            return []
        from apps.blog.permissions import public_posts
        from apps.blog.public_views import public_surface_enabled

        if not public_surface_enabled():
            return []
        return public_posts().select_related("blog").order_by("-published_at", "-id")

    def lastmod(self, item: Any) -> Any:
        return item.updated_at


SITEMAPS: dict[str, type[Sitemap]] = {
    "pages": PublicPagesSitemap,
    "help": HelpSitemap,
    "blog": BlogPostSitemap,
}


def sitemap(request: HttpRequest) -> HttpResponse:
    if not sitemap_enabled():
        raise Http404("No sitemap")
    return sitemap_view(request, sitemaps=SITEMAPS)


#: Served when the project has no static/robots.txt of its own.
DEFAULT_ROBOTS = "User-agent: *\nAllow: /\n"


def robots_txt(request: HttpRequest) -> HttpResponse:
    """The project's ``static/robots.txt`` (or allow-all), plus a ``Sitemap:``
    line with the sitemap's absolute URL when the sitemap is on."""
    path = finders.find("robots.txt")
    body = DEFAULT_ROBOTS
    if path:
        with open(path, encoding="utf-8") as f:
            body = f.read()
    body = body.rstrip("\n") + "\n"
    if sitemap_enabled() and "sitemap:" not in body.lower():
        body += f"\nSitemap: {request.build_absolute_uri(reverse('sitemap'))}\n"
    return HttpResponse(body, content_type="text/plain; charset=utf-8")
