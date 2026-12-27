"""System checks for the MCP server.

``mcp_server.W001``: an entry in ``MCP_OAUTH_NATIVE_REDIRECT_SCHEMES`` that the
OAuth authorize endpoint ignores. The setting lists private-use schemes for
native apps (``claude``); a web scheme (``http`` would otherwise lift the
loopback-only rule), a scheme that runs code (``javascript``) or a malformed
entry is dropped there. The check says so at deploy time, instead of a client
finding out from a refused connection.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.checks import Warning as CheckWarning
from django.core.checks import register


@register()
def check_native_redirect_schemes(app_configs: Any, **kwargs: Any) -> list[CheckWarning]:
    if not getattr(settings, "SMALLSTACK_MCP_ENABLED", True) or not getattr(settings, "MCP_ENABLE_OAUTH", True):
        return []
    from apps.mcp.oauth_views import native_redirect_schemes

    _accepted, ignored = native_redirect_schemes()
    if not ignored:
        return []
    return [
        CheckWarning(
            f"MCP_OAUTH_NATIVE_REDIRECT_SCHEMES entries ignored: {', '.join(repr(s) for s in ignored)}",
            hint=(
                "List only native-app schemes, e.g. 'claude' or 'com.example.app'. https (any host) and "
                "http on a loopback host are always accepted and can't be widened here; javascript, data, "
                "file and similar are always refused; a scheme is two or more letters, digits, '+', '-' or '.'."
            ),
            id="mcp_server.W001",
        )
    ]
