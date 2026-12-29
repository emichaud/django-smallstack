"""Models for request activity tracking."""

from django.conf import settings
from django.db import models


class RequestLog(models.Model):
    """Logs individual HTTP requests for lightweight activity tracking."""

    path = models.CharField(max_length=2048)
    method = models.CharField(max_length=10)
    status_code = models.PositiveSmallIntegerField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    api_token = models.ForeignKey(
        "smallstack.APIToken",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="request_logs",
    )
    # A superuser viewing the site as another account (apps.access.view_as)
    # made the request: ``user`` is the admin, this is the account viewed.
    viewed_as = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    request_id = models.CharField(max_length=255, blank=True, default="")
    # The URL pattern that served the request ("/smallstack/approvals/requests/<int:pk>/"),
    # stamped by the middleware from request.resolver_match. Empty when nothing
    # matched (a 404 for a path we do not serve — the probe candidates). Lets the
    # activity pages group traffic by *resource* instead of by raw path.
    route = models.CharField(max_length=255, blank=True, default="", db_index=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    response_time_ms = models.PositiveIntegerField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")
    # The request read the request log's own numbers (the ``smallstack_requests``
    # dataset: a metric, card or goal over it, its REST or MCP query). Kept here
    # for the record, and left out of that dataset, so reading a request count
    # never moves it (OPS26). See ``apps.activity.reads``.
    # db_default: the release still serving during a deploy inserts rows without this column (P1-8).
    reads_log = models.BooleanField(default=False, db_default=False)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["path"]),
            models.Index(fields=["status_code"]),
        ]

    def __str__(self) -> str:
        return f"{self.method} {self.path} [{self.status_code}]"

    @property
    def resource_key(self) -> str:
        """The grouping key the activity pages use: the route, else the raw path."""
        return self.route or self.path
