"""Body text on the pages with the most small text is at least 12px (page-experience PX-7).

Lighthouse's mobile legible-font-size audit passes a page at 60% legible, and
every page did, but at 360px most of the text on some staff pages was under
12px: the status overview 96%, search 85%, webhooks 73%, datasets 71%, the
sign-up form 67%, MCP 66%, API 51%. The body text there (descriptions, help
text, monitor details, the health checks' detail) was 0.75-0.85rem; the root is
14px (theme.css), so 0.85rem is 11.9px and 0.86rem the smallest that is 12px.
Badges and small caps labels stay small on purpose. Measured share at 360px
after: overview 1%, search 50%, webhooks 42%, datasets 19%, sign-up 3%, MCP 14%,
API 20% (probes/C3/small_text.*.txt in the round's results).
"""

from __future__ import annotations

import re

from apps.smallstack import template_hygiene

ROOT = template_hygiene.REPO_ROOT
ROOT_PX = 14  # html { font-size: 14px } in smallstack/css/theme.css

#: (stylesheet, selector) whose own font-size must be 12px or more.
CSS_RULES = [
    ("apps/heartbeat/static/heartbeat/css/templates/status_overview-1.css", ".svc-monitor-meta"),
    ("apps/heartbeat/static/heartbeat/css/templates/status_overview-1.css", ".site-core-item"),
    ("apps/heartbeat/static/heartbeat/css/templates/status_overview-1.css", ".status-category-hint"),
    ("apps/search/static/search/css/templates/search_page.css", ".ssearch-signature"),
    ("apps/search/static/search/css/templates/search_page.css", ".ssearch-coda"),
    ("apps/datasets/static/datasets/css/templates/index.css", ".ds-desc"),
    ("apps/datasets/static/datasets/css/templates/browse.css", ".ds-meta"),
    ("apps/smallstack/static/smallstack/css/theme.css", ".auth-form label"),
    ("apps/smallstack/static/smallstack/css/theme.css", ".auth-form .helptext"),
    ("apps/smallstack/static/smallstack/css/theme.css", ".terms-notice"),
]

#: (template or module, a line it must carry, which sizes the body text there).
INLINE = [
    (
        "apps/search/templates/search/search_page.html",
        "font-family: var(--font-monospace); font-size: 0.86rem; color: var(--body-fg)",
    ),
    ("apps/webhooks/views.py", "display:block; font-size:0.86rem; margin:2px 0;"),
    ("apps/webhooks/templates/webhooks/dashboard.html", "font-size: 0.86rem; margin-top: 0;"),
    ("apps/mcp/templates/mcp/admin/_health_row.html", 'vertical-align: top; font-size: 0.86rem;">'),
    ("apps/mcp/templates/mcp/admin/_health_row.html", "font-size: inherit;\">{{ k }}</dt>"),
]


def _px(value: str, unit: str) -> float:
    return float(value) * (ROOT_PX if unit == "rem" else 1)


def test_body_text_rules_are_12px_or_more() -> None:
    small = []
    for path, selector in CSS_RULES:
        css = (ROOT / path).read_text()
        rule = re.search(rf"(?:^|\}})\s*{re.escape(selector)}\s*\{{([^}}]*)\}}", css, re.M)
        assert rule, f"{selector} not found in {path}"
        size = re.search(r"font-size:\s*([0-9.]+)(rem|px)", rule.group(1))
        assert size, f"{selector} in {path} sets no font-size"
        if _px(*size.groups()) < 12:
            small.append(f"{path} {selector} {size.group(1)}{size.group(2)} = {_px(*size.groups()):.2f}px")
    assert small == [], small


def test_inline_body_text_is_12px_or_more() -> None:
    missing = [f"{path}: {line}" for path, line in INLINE if line not in (ROOT / path).read_text()]
    assert missing == [], missing
