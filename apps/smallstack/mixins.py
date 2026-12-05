"""Reusable view mixins for SmallStack."""

from collections.abc import Callable
from functools import wraps
from typing import TypeVar, cast

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponseBase, HttpResponseForbidden, HttpResponseRedirect

# A view function of any signature returning any response (a streaming CSV
# export included); the decorator hands back the same type it was given.
ViewFunc = TypeVar("ViewFunc", bound=Callable[..., HttpResponseBase])


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Mixin that restricts access to staff users.

    If the user is authenticated but not staff, raises 403 instead of
    redirecting to the login page (which is confusing when already logged in).
    """

    # Supplied by the View this mixin is always combined with.
    request: HttpRequest

    def test_func(self) -> bool:
        return self.request.user.is_staff

    def handle_no_permission(self) -> HttpResponseRedirect:
        if self.request.user.is_authenticated:
            raise PermissionDenied
        return super().handle_no_permission()


class SuperuserRequiredMixin(StaffRequiredMixin):
    """Restricts a view to active superusers: 403 for anyone else signed in,
    the login page for an anonymous visitor.

    For pages whose content no permission can safely narrow, such as the
    database backups (a copy of the database holds every password hash)."""

    def test_func(self) -> bool:
        user = self.request.user
        return bool(user.is_active and user.is_superuser)


def staff_required(view_func: ViewFunc) -> ViewFunc:
    """Function-view counterpart to :class:`StaffRequiredMixin`.

    Returns a 403 for **any** non-staff caller — including anonymous users —
    rather than redirecting to login. These endpoints are typically htmx/XHR
    or POST handlers where a login redirect is useless to the caller, so a
    flat 403 is the correct response.
    """

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        if not request.user.is_staff:
            return HttpResponseForbidden("Staff access required.")
        return view_func(request, *args, **kwargs)

    return cast(ViewFunc, _wrapped)
