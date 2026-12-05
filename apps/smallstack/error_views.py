"""The project's error handlers.

``handler403`` (config/urls.py) points at :func:`permission_denied`. Django's
default passes ``str(exception)`` to ``403.html`` for any ``PermissionDenied``,
whoever raised it. This one passes ``refusal``, the message only when SmallStack
raised it on purpose as a :class:`~apps.smallstack.exceptions.Refusal`, so the
page can say *why* (the permission a CRUDView requires) without ever showing a
library's or an internal check's exception text.
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponseForbidden
from django.template import loader
from django.views.decorators.csrf import requires_csrf_token
from django.views.defaults import ERROR_403_TEMPLATE_NAME

from .exceptions import Refusal


@requires_csrf_token
def permission_denied(request: HttpRequest, exception: Exception, template_name: str = ERROR_403_TEMPLATE_NAME):
    refusal = str(exception) if isinstance(exception, Refusal) else ""
    template = loader.get_template(template_name)
    # `exception` is the refusal too (blank otherwise): Django's default put any
    # exception text here, and a project's own 403.html may render it.
    return HttpResponseForbidden(template.render({"refusal": refusal, "exception": refusal}, request))
