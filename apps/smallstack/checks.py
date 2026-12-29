"""System checks for SmallStack: release metadata, and CRUDView gates the
off-page surfaces can't see.

The first: the version SmallStack advertises is derived from the *installed
distribution*, not from `pyproject.toml`. That is a build artifact, so it can
silently lag the source of truth — and every surface that reports a version
(`SMALLSTACK_VERSION`, `MCP_SERVER_VERSION`, OpenAPI `info.version`) reads from
the same chain, so all of them can agree with each other while all of them are
wrong. Four witnesses, one source.

The failure is silent by construction: nothing errors, the app serves a
plausible number, and a downstream consumer making a compatibility decision from
`info.version` gets a confident wrong answer. Same shape as the three checks in
`apps/tasks/checks.py` — convert a silent drift into a loud one.

The last (``smallstack.W003``): a CRUDView whose mixin narrows access past
staff gates its pages, but REST, MCP and search don't run mixins. They refuse
such a view rather than serve what the page refuses; the check says why, before
someone finds out from a 403.

``smallstack.E001``: a project template tag library with the same name as one
of SmallStack's. Django keeps one per name and only warns, so a page breaks on
``{% load %}`` far from the cause.
"""

from __future__ import annotations

import os
import tomllib
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.checks import Warning as CheckWarning
from django.core.checks import register

DISTRIBUTION = "django-smallstack"


def _pyproject_version() -> str | None:
    """The source-of-truth version, or ``None`` if pyproject.toml isn't readable."""
    try:
        path = Path(settings.BASE_DIR) / "pyproject.toml"
        return str(tomllib.loads(path.read_text())["project"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError, TypeError, AttributeError):
        return None


@register()
def check_reported_version_is_not_stale(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """Warn when the installed distribution's version has drifted from pyproject.

    Skipped in three cases, each of which makes the comparison meaningless
    rather than clean:

    * the distribution isn't installed — settings then read ``pyproject.toml``
      directly, so no drift is possible;
    * ``pyproject.toml`` isn't readable (a wheel-only deploy) — there is nothing
      to compare against, and asserting drift from an absent file would be a
      guess;
    * ``SMALLSTACK_VERSION`` is explicitly overridden — the reported version is
      then deliberately decoupled from the package, so a stale install is not
      what anyone is serving. Not warning about a deliberate opt-out is the same
      rule as ``tasks.W001``.
    """
    try:
        installed = installed_version(DISTRIBUTION)
    except PackageNotFoundError:
        return []
    declared = _pyproject_version()
    if declared is None or declared == installed:
        return []
    # Its default *is* the installed version, so a difference means an override.
    if getattr(settings, "SMALLSTACK_VERSION", installed) != installed:
        return []
    return [
        CheckWarning(
            f"SmallStack reports version {installed!r}, but pyproject.toml declares {declared!r}. "
            "The installed distribution is stale, so every version surface is reporting the old "
            "number.",
            hint=(
                "Reinstall the package so the metadata catches up — `make setup`, or "
                "`uv sync --extra dev` (a bare `uv sync` installs it but prunes the dev extras, "
                "taking pytest/ruff/mypy with them). This normally means a version bump was "
                "committed without reinstalling: "
                "SMALLSTACK_VERSION, MCP_SERVER_VERSION and the OpenAPI info.version all derive "
                "from the installed distribution, so they will agree with each other and still be "
                "wrong. Set SMALLSTACK_VERSION explicitly if you version your API contract "
                "independently of the package."
            ),
            id="smallstack.W001",
        )
    ]


@register()
def check_api_session_csrf_switch(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """``SMALLSTACK_API_SESSION_CSRF`` was removed in 0.36.0; say so to a
    project that still sets it, which may be counting on writes it allowed."""
    if not hasattr(settings, "SMALLSTACK_API_SESSION_CSRF") and "SMALLSTACK_API_SESSION_CSRF" not in os.environ:
        return []
    return [
        CheckWarning(
            "SMALLSTACK_API_SESSION_CSRF is no longer read: REST API writes on a browser session always need "
            "the CSRF token, and are refused (403) without it.",
            hint=(
                "The escape hatch was removed in 0.36.0. Make the callers send X-CSRFToken (the csrftoken "
                "cookie) or use an API token, then remove the setting."
            ),
            id="smallstack.W002",
        )
    ]


def _crud_views() -> list[Any]:
    """Every concrete CRUDView subclass, once the URLconf (which imports the
    views modules) has loaded."""
    from django.urls import get_resolver

    from apps.smallstack.crud import CRUDView

    get_resolver().url_patterns  # noqa: B018 — imports every views module
    seen: list[Any] = []
    stack = list(CRUDView.__subclasses__())
    while stack:
        cls = stack.pop()
        if cls not in seen:
            seen.append(cls)
            stack.extend(cls.__subclasses__())
    return [c for c in seen if getattr(c, "model", None) is not None]


@register()
def check_off_page_surfaces_see_the_gate(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """A CRUDView on REST, MCP or search whose mixin narrows access in a way
    those surfaces can't evaluate. They refuse it (fail closed), so its API is
    403 for everyone until the view says what it requires."""
    out: list[CheckWarning] = []
    for view in sorted(_crud_views(), key=lambda c: f"{c.__module__}.{c.__qualname__}"):
        if not (view.enable_api or view.enable_mcp or view.enable_search):
            continue
        unseen = view.unevaluated_mixins()
        if not unseen:
            continue
        names = ", ".join(m.__name__ for m in unseen)
        if set(unseen) & set(view._view_mixin_gates()):
            msg = (
                f"{view.__module__}.{view.__qualname__} is narrowed per action by {names} in view_mixins, "
                "which REST, MCP and search don't run, so they refuse every request to it."
            )
            hint = (
                "Override has_model_permission(request, action) on the CRUDView to say the same rule per "
                "action, so the page and every other surface check the same thing. required_permission "
                "applies to every action, so it can't stand in for a per-action gate."
            )
        else:
            msg = (
                f"{view.__module__}.{view.__qualname__} is narrowed by {names}, which REST, MCP and search "
                "don't run, so they refuse every request to it."
            )
            hint = (
                "Declare required_permission on the CRUDView (a permission, a list of them, or a "
                "callable(request) -> bool), so the page and every other surface check the same thing. "
                "Overriding has_model_permission also works. A mixin whose dispatch never refuses anyone "
                "can say so with narrows_access = False."
            )
        out.append(CheckWarning(msg, hint=hint, obj=view, id="smallstack.W003"))
    return out


def _tag_library_sources() -> dict[str, list[str]]:
    """Every template tag library name → the modules that define it: each
    installed app's ``templatetags`` package, and ``libraries`` in each
    Django ``TEMPLATES`` entry (the same sources ``templates.W003`` reads)."""
    from django.template.backends.django import get_template_tag_modules

    sources: dict[str, list[str]] = {}
    for conf in getattr(settings, "TEMPLATES", []):
        if conf.get("BACKEND") != "django.template.backends.django.DjangoTemplates":
            continue
        for name, module in (conf.get("OPTIONS") or {}).get("libraries", {}).items():
            sources.setdefault(name, []).append(str(module))
    for name, module in get_template_tag_modules():
        sources.setdefault(name, []).append(module)
    return sources


def _is_framework_module(module: str) -> bool:
    from apps.smallstack.template_hygiene import FRAMEWORK_APPS

    parts = module.split(".")
    return len(parts) > 2 and parts[0] == "apps" and parts[1] in FRAMEWORK_APPS and parts[2] == "templatetags"


@register()
def check_framework_tag_libraries_not_shadowed(app_configs: Any, **kwargs: Any) -> list[Any]:
    """A project tag library with the same name as one of SmallStack's.

    Django keeps one library per name, the last app in INSTALLED_APPS (or a
    ``TEMPLATES`` ``libraries`` entry) winning, and only warns
    (``templates.W003``). So either the project's pages or SmallStack's break
    on ``{% load %}``, depending on app order, with an error that names a
    missing tag rather than the collision. This is an error: rename the
    project's library.
    """
    from django.core.checks import Error

    out: list[Any] = []
    for name, modules in sorted(_tag_library_sources().items()):
        ours = [m for m in modules if _is_framework_module(m)]
        theirs = [m for m in modules if not _is_framework_module(m)]
        if not ours or not theirs:
            continue
        out.append(
            Error(
                f"The template tag library {name!r} is defined by SmallStack ({', '.join(ours)}) and by "
                f"{', '.join(theirs)}. Django keeps only one, so {{% load {name} %}} breaks either SmallStack's "
                "pages or yours.",
                hint=(
                    f"Rename your library (the module {theirs[0].rsplit('.', 1)[-1]}.py, or its TEMPLATES "
                    "'libraries' key) and its {% load %} lines; a project prefix such as "
                    f"'<project>_{name}' can't collide. SmallStack's libraries are smallstack_* or named for "
                    "their app."
                ),
                id="smallstack.E001",
            )
        )
    return out


@register()
def check_sitemaps_app_installed(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """``/sitemap.xml`` needs ``django.contrib.sitemaps`` (its template). Without
    it the sitemap is a 404 and robots.txt leaves its line out (main-review G3-5)."""
    from . import sitemaps

    if not getattr(settings, "SMALLSTACK_SITEMAP_ENABLED", True) or sitemaps.sitemaps_app_installed():
        return []
    return [
        CheckWarning(
            "SMALLSTACK_SITEMAP_ENABLED is on but django.contrib.sitemaps isn't installed, so /sitemap.xml "
            "is a 404 and robots.txt has no Sitemap line.",
            hint=(
                'Add "django.contrib.sitemaps" to INSTALLED_APPS (the base settings list it), '
                "or set SMALLSTACK_SITEMAP_ENABLED = False."
            ),
            id="smallstack.W004",
        )
    ]


@register()
def check_user_model_can_limit_tokens(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    """``smallstack.W005``: the User model lacks ``TokenLimitedUserMixin``, so
    every group-limited token is refused (and none can be minted). Said here,
    not first as a 401 on a token that looks active (evaluation 56, T4-3)."""
    from django.contrib.auth import get_user_model

    from .token_groups import TokenLimitedUserMixin

    model = get_user_model()
    if issubclass(model, TokenLimitedUserMixin):
        return []
    return [
        CheckWarning(
            f"{model._meta.label} doesn't include TokenLimitedUserMixin, so API tokens can't be limited to groups: "
            "minting one is refused, and one minted earlier is refused on every request.",
            hint="Add apps.smallstack.token_groups.TokenLimitedUserMixin as the User model's first base.",
            obj=model,
            id="smallstack.W005",
        )
    ]
