"""SmallStack's template tag libraries can't be shadowed silently.

Django keeps one library per name (the last app wins) and only warns
(``templates.W003``), so a downstream with its own ``access_tags`` broke either
its navbar or the Access evidence pages depending on INSTALLED_APPS order. The
Access libraries are now ``smallstack_access`` / ``smallstack_access_approvals``,
and ``smallstack.E001`` is an error for any framework library a project shadows.
"""

from __future__ import annotations

import copy

import pytest
from django.template.backends.django import get_template_tag_modules

from apps.smallstack import checks
from apps.smallstack.checks import check_framework_tag_libraries_not_shadowed


def _ids(errors) -> list[str]:
    return [e.id for e in errors]


def test_smallstack_ships_no_collision():
    assert check_framework_tag_libraries_not_shadowed(None) == []


def test_the_access_libraries_are_namespaced():
    names = {name for name, module in get_template_tag_modules() if module.startswith("apps.access.")}
    assert names == {"smallstack_access", "smallstack_access_approvals"}


def test_a_project_app_shadowing_a_framework_library_is_an_error(monkeypatch):
    real = list(get_template_tag_modules())
    monkeypatch.setattr(
        "django.template.backends.django.get_template_tag_modules",
        lambda: iter(real + [("theme_tags", "calls.templatetags.theme_tags")]),
    )
    errors = check_framework_tag_libraries_not_shadowed(None)
    assert _ids(errors) == ["smallstack.E001"]
    assert "theme_tags" in errors[0].msg and "calls.templatetags.theme_tags" in errors[0].msg


def test_a_templates_libraries_entry_shadowing_one_is_an_error(settings):
    templates = copy.deepcopy(settings.TEMPLATES)
    templates[0].setdefault("OPTIONS", {})["libraries"] = {"crud_tags": "project.tags.crud"}
    settings.TEMPLATES = templates
    assert _ids(check_framework_tag_libraries_not_shadowed(None)) == ["smallstack.E001"]


@pytest.mark.parametrize("name", ["access_tags", "access_approval_tags", "website_tags"])
def test_a_project_library_with_its_own_name_is_fine(monkeypatch, name):
    real = list(get_template_tag_modules())
    monkeypatch.setattr(
        "django.template.backends.django.get_template_tag_modules",
        lambda: iter(real + [(name, f"calls.templatetags.{name}")]),
    )
    assert check_framework_tag_libraries_not_shadowed(None) == []


def test_only_app_templatetags_packages_count_as_framework():
    assert checks._is_framework_module("apps.access.templatetags.smallstack_access")
    assert not checks._is_framework_module("apps.website.templatetags.site_tags")
    assert not checks._is_framework_module("calls.templatetags.theme_tags")
