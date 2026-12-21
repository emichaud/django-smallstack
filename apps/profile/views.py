"""
Views for the profile app.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse_lazy
from django.views import View
from django.views.generic import DetailView, UpdateView

from apps.smallstack.row_versions import RowVersionMixin

from .forms import UserProfileForm
from .models import UserProfile

User = get_user_model()


class ProfileView(LoginRequiredMixin, DetailView):
    """View for displaying the current user's profile."""

    model = UserProfile
    template_name = "profile/profile.html"
    context_object_name = "profile"

    def get_object(self, queryset: QuerySet | None = None) -> UserProfile:
        """Get the current user's profile."""
        return get_object_or_404(UserProfile, user=self.request.user)


class ProfileEditView(LoginRequiredMixin, RowVersionMixin, UpdateView):
    """View for editing the current user's profile."""

    model = UserProfile
    form_class = UserProfileForm
    template_name = "profile/profile_edit.html"
    context_object_name = "profile"
    success_url = reverse_lazy("profile")

    def get_object(self, queryset: QuerySet | None = None) -> UserProfile:
        """Get the current user's profile."""
        return get_object_or_404(UserProfile, user=self.request.user)

    # ``# type: ignore[override]`` on form_valid below: the annotation narrows
    # to this view's own ``form_class``, which django-stubs 6.1 flags as a Liskov
    # violation against ``FormMixin.form_valid(form: ModelForm[Any])``. Django only
    # ever passes ``get_form()``'s result, so the narrower type is accurate at
    # runtime and more useful to a reader. Parameterising the base class
    # (``UpdateView[Model, Form]``) would be the formally-correct fix, but that
    # needs ``django_stubs_ext.monkeypatch()`` at runtime and django-stubs is a
    # dev-only dependency here.
    def form_valid(self, form: UserProfileForm) -> HttpResponse:  # type: ignore[override]
        """Add success message on form save."""
        messages.success(self.request, "Profile updated successfully.")
        return super().form_valid(form)


class ThemePreferenceView(LoginRequiredMixin, View):
    """Save theme preference via htmx POST."""

    def post(self, request: HttpRequest) -> HttpResponse:
        theme = request.POST.get("theme", "").strip()
        if theme in ("dark", "light"):
            profile = get_object_or_404(UserProfile, user=request.user)
            profile.theme_preference = theme
            profile.save(update_fields=["theme_preference"])
        return HttpResponse(status=204)


class PalettePreferenceView(LoginRequiredMixin, View):
    """Save color palette preference via htmx POST."""

    VALID_PALETTES = {"", "django", "high-contrast", "dark-blue", "orange", "purple", "gold"}

    def post(self, request: HttpRequest) -> HttpResponse:
        palette = request.POST.get("palette", "").strip()
        if palette in self.VALID_PALETTES:
            profile = get_object_or_404(UserProfile, user=request.user)
            profile.color_palette = palette
            profile.save(update_fields=["color_palette"])
        return HttpResponse(status=204)


def _blogs_for_profile(viewer: Any, profile_user: Any) -> list[Any]:
    """Blogs to show on a profile: the ones `viewer` may read. The owner sees
    all of their own; everyone else sees what visibility admits. Soft
    dependency — a project that drops apps.blog loses only the card."""
    try:
        from django.apps import apps as django_apps

        if not django_apps.is_installed("apps.blog"):
            return []
        from apps.blog import permissions as blog_permissions
        from apps.blog.models import Blog

        return list(
            blog_permissions.viewable_blogs(viewer, Blog.objects.filter(owner=profile_user))
            .order_by("name")
        )
    except Exception:  # noqa: BLE001 — a profile page must not break on the blog
        return []


class ProfileDetailView(DetailView):
    """View for displaying any user's public profile.

    Anonymous access is on by default; ``SMALLSTACK_PUBLIC_PROFILES = False``
    requires sign-in. A public page answers 200/404 per username, which lets an
    anonymous visitor enumerate accounts.
    """

    model = UserProfile
    template_name = "profile/profile_detail.html"
    context_object_name = "profile"

    def dispatch(self, request: HttpRequest, *args, **kwargs):
        from django.conf import settings

        if not getattr(settings, "SMALLSTACK_PUBLIC_PROFILES", True) and not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path())
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset: QuerySet | None = None) -> UserProfile:
        """Get the profile by username from URL."""
        username = self.kwargs.get("username")
        user = get_object_or_404(User, username=username)
        return get_object_or_404(UserProfile, user=user)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["blogs"] = _blogs_for_profile(self.request.user, self.object.user)
        return context
