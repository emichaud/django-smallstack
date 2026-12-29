"""A renamed address still answers (REF26).

Changing a dashboard's, report's, goal list's or playlist's slug left every
link, bookmark, playlist URL and script holding the old one at a bare 404.
Now the old slug is remembered (``RenamedSlug``, written by a ``pre_save``
signal) and the routes that take a slug — the pages under
``dashboards/d|r|g|p/<slug>/`` and the JSON routes under
``dashboards/api/boards|reports|goals|playlists/<slug>/`` — answer a request
for it, when it would otherwise be a 404, with a redirect to the same route
under the current slug:

- ``302`` for GET/HEAD and ``307`` for any other method (it keeps the method
  and the body, so a PATCH to the old address lands on the new one). Not 301:
  the old slug may be taken by another row later, and a browser caches a 301.
- A JSON route's redirect carries ``{"slug", "location"}`` as its body, for a
  client that doesn't follow redirects.
- Only for someone who may open the row (``visible_to``): to anyone else the
  old address is the 404 it was, so the new slug isn't told to them.
"""

from __future__ import annotations

import functools
from typing import Any, Callable

from django.db.models import Model
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import URLPattern, reverse

#: The models whose slug is an address, and the URL kwarg that carries it.
SLUG_KWARG = "slug"


def _label(model: type[Model]) -> str:
    return model._meta.label


def remember_rename(sender: type[Model], instance: Any, raw: bool = False, **kwargs: Any) -> None:
    """``pre_save``: when a saved row's slug changes, keep the old one."""
    from .models import RenamedSlug

    if raw:
        return
    label = _label(sender)
    # The row now answering to this slug (new or renamed) needs no redirect for it.
    RenamedSlug.objects.filter(model=label, old_slug=instance.slug).delete()
    if not instance.pk:
        return
    previous = sender._base_manager.filter(pk=instance.pk).values_list("slug", flat=True).first()
    if previous and previous != instance.slug:
        RenamedSlug.objects.update_or_create(model=label, old_slug=previous, defaults={"object_id": instance.pk})


def forget_renames(sender: type[Model], instance: Any, **kwargs: Any) -> None:
    """``post_delete``: a deleted row's old addresses are 404s again."""
    from .models import RenamedSlug

    RenamedSlug.objects.filter(model=_label(sender), object_id=instance.pk).delete()


def current_slug(model: type[Model], old_slug: str, user: Any) -> str | None:
    """The slug the row once at *old_slug* has now, if *user* may open it."""
    from .models import RenamedSlug

    rename = RenamedSlug.objects.filter(model=_label(model), old_slug=old_slug).first()
    if rename is None:
        return None
    rows = model._default_manager.filter(pk=rename.object_id)
    visible = getattr(rows, "visible_to", None)
    rows = visible(user) if visible is not None else rows.none()
    slug = rows.values_list("slug", flat=True).first()
    return slug if slug and slug != old_slug else None


def renamed_note(model: type[Model], old_slug: Any, user: Any) -> str:
    """For an MCP not-found: `` — renamed to 'new'; call again with slug='new'``
    when *old_slug* is a renamed address of a row *user* may open, else ``""``
    (the same not-found as a missing key, so the new slug isn't told to anyone
    else). The MCP twin of the pages' and REST's redirect (D4-3, evaluation 56)."""
    slug = current_slug(model, str(old_slug or ""), user)
    return f" — it was renamed to {slug!r}; call again with slug={slug!r}" if slug else ""


def _redirect(request: HttpRequest, url_name: str, kwargs: dict[str, Any], slug: str, as_json: bool) -> HttpResponse:
    location = reverse(url_name, kwargs={**kwargs, SLUG_KWARG: slug})
    if request.META.get("QUERY_STRING"):
        location = f"{location}?{request.META['QUERY_STRING']}"
    status = 302 if request.method in ("GET", "HEAD") else 307
    response: HttpResponse
    if as_json:
        response = JsonResponse({"slug": slug, "location": location}, status=status)
        response["Location"] = location
        response.url = location  # type: ignore[attr-defined]  # as HttpResponseRedirect has it
    else:
        response = HttpResponseRedirect(location, status=status)
    return response


def following_renames(view: Callable[..., Any], model: type[Model], url_name: str, as_json: bool) -> Callable[..., Any]:
    """*view*, sending a request for a renamed slug on to the current one."""

    @functools.wraps(view)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        missing: Http404 | None = None
        try:
            response = view(request, *args, **kwargs)
        except Http404 as exc:
            response, missing = None, exc
        if response is not None and getattr(response, "status_code", None) != 404:
            return response
        slug = current_slug(model, str(kwargs.get(SLUG_KWARG, "")), getattr(request, "user", None))
        if slug is not None:
            return _redirect(request, url_name, kwargs, slug, as_json)
        if missing is not None:
            raise missing  # the view's own 404, message and all (G1-2's parity)
        return response

    return wrapped


def follow_renames(patterns: list[Any], prefixes: dict[str, type[Model]]) -> list[Any]:
    """Wrap each pattern whose route starts with one of *prefixes* and takes a
    ``<slug:slug>``. ``prefixes`` maps a route prefix to the model it names."""
    for pattern in patterns:
        if not isinstance(pattern, URLPattern) or not pattern.name:
            continue
        route = str(pattern.pattern)
        if "<slug:slug>" not in route:
            continue
        for prefix, model in prefixes.items():
            if route.startswith(prefix):
                pattern.callback = following_renames(
                    pattern.callback, model, pattern.name, as_json=route.startswith("dashboards/api/")
                )
                break
    return patterns
