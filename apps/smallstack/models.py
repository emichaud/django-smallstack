"""Models for the SmallStack core app."""

import hashlib
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.contrib.auth.models import Group


class BackupRecord(models.Model):
    """Tracks database backup history — successes, failures, and pruned files."""

    STATUS_CHOICES = [
        ("success", "Success"),
        ("failed", "Failed"),
        ("pruned", "Pruned"),
    ]

    TRIGGER_CHOICES = [
        ("manual", "Manual"),
        ("command", "Command"),
        ("scheduler", "Scheduler"),
        ("system", "System"),
    ]

    created_at = models.DateTimeField(auto_now_add=True)
    filename = models.CharField(max_length=255, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    duration_ms = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES)
    error_message = models.TextField(blank=True)
    triggered_by = models.CharField(max_length=10, choices=TRIGGER_CHOICES, default="manual")
    pruned_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.filename or 'failed'} ({self.status})"

    def get_absolute_url(self) -> str:
        return reverse("smallstack:backup_detail", kwargs={"pk": self.pk})

    @property
    def is_pruned(self) -> bool:
        return self.pruned_at is not None

    @property
    def file_exists(self) -> bool:
        """Check if the backup file still exists on disk."""
        if self.pruned_at:
            return False
        if not self.filename:
            return False
        backup_dir = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
        return (backup_dir / self.filename).exists()


class APIToken(models.Model):
    """Bearer token for REST API authentication.

    Tokens are stored as SHA-256 hashes with an 8-character prefix for lookup.
    The raw key is shown once at creation and cannot be retrieved later.
    """

    TOKEN_LENGTH = 40
    PREFIX_LENGTH = 8

    TOKEN_TYPE_CHOICES = [
        ("login", "Login"),
        ("manual", "Manual"),
        # OAuth/PKCE-issued tokens (typically MCP clients via dynamic
        # client registration + authorize/exchange). Tagged distinctly
        # so audit trails can tell client-issued tokens apart from human-
        # minted ones — round-2 audit §4.7.
        ("oauth", "OAuth"),
    ]
    ACCESS_LEVEL_CHOICES = [
        ("auth", "Auth"),
        ("staff", "Staff"),
        ("readonly", "Readonly"),
    ]

    name = models.CharField(max_length=100)
    prefix = models.CharField(max_length=8, db_index=True)
    hashed_key = models.CharField(max_length=64)
    description = models.TextField(blank=True, default="")
    token_type = models.CharField(max_length=10, choices=TOKEN_TYPE_CHOICES, default="manual")
    access_level = models.CharField(max_length=10, choices=ACCESS_LEVEL_CHOICES, default="staff", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Rewritten by every request the token makes: not a change to the token
    # (row_versions.py), or it could never be edited while in use.
    row_version_ignore = ("last_used_at", "request_count")

    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    request_count = models.PositiveIntegerField(default=0)
    # Requests a minute this token may make, reads and writes alike, instead of
    # the site's limits (rate_limits.py). Blank: the site's; 0: no limit.
    rate_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="requests per minute",
        help_text="Blank uses the site's limits; 0 means no limit.",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_tokens",
    )

    # Limited to what ``groups`` grant (token_groups.py). A column of its own,
    # so a token whose last group is deleted can do nothing, not everything.
    group_limited = models.BooleanField(
        default=False,
        verbose_name="limited to groups",
        help_text="Holds only what its groups grant, out of what its owner may do.",
    )
    groups = models.ManyToManyField("auth.Group", blank=True, related_name="api_tokens")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}…) — {self.user}"

    def revoke(self) -> None:
        """Soft-delete: deactivate and record revocation time."""
        self.is_active = False
        self.revoked_at = timezone.now()
        self.save(update_fields=["is_active", "revoked_at"])

    def is_valid(self) -> bool:
        """Check if token is active and not expired."""
        if not self.is_active:
            return False
        if self.expires_at and timezone.now() > self.expires_at:
            return False
        return True

    # Machine-readable reasons a token cannot authenticate. Callers map these
    # onto their own error envelopes; the strings are the contract.
    REJECT_REVOKED = "revoked"
    REJECT_EXPIRED = "expired"
    REJECT_USER_INACTIVE = "user_inactive"

    def rejection_reason(self) -> str | None:
        """Why this token cannot authenticate right now; ``None`` when usable.

        ``is_valid()`` only covers the *token*. Deactivating the account
        (``is_active=False``) is the standard offboarding action and must revoke
        every credential the account holds — otherwise an already-minted bearer
        token keeps full authority (including approval authority) after the
        human has been offboarded. Interactive login already refuses an inactive
        user (``ModelBackend.user_can_authenticate``); the token path must
        agree, so this is the single place that decides.
        """
        if self.revoked_at is not None or not self.is_active:
            return self.REJECT_REVOKED
        if self.expires_at and timezone.now() > self.expires_at:
            return self.REJECT_EXPIRED
        if not getattr(self.user, "is_active", False):
            return self.REJECT_USER_INACTIVE
        return None

    @classmethod
    def _generate_raw_key(cls) -> tuple[str, str, str]:
        """Generate a raw API key and return (raw_key, prefix, hashed_key).

        The prefix never starts with ``-``. ``token_urlsafe`` uses the base64url
        alphabet, which includes ``-``, so roughly 1.4% of tokens got a prefix
        that argparse reads as an option flag — making ``sc token revoke
        -AbC1234`` (and every other prefix-taking command) fail with a usage
        error for those tokens, and making the CLI's own test suite flaky at the
        same rate. Re-rolling is free and costs no entropy: the key is still 40
        random bytes.
        """
        while True:
            raw_key = secrets.token_urlsafe(cls.TOKEN_LENGTH)
            prefix = raw_key[: cls.PREFIX_LENGTH]
            if not prefix.startswith("-"):
                break
        hashed = hashlib.sha256(raw_key.encode()).hexdigest()
        return raw_key, prefix, hashed

    @classmethod
    def create_token(
        cls,
        user,
        name="API Token",
        description="",
        expires_at=None,
        token_type="manual",
        access_level="staff",
        groups: "Iterable[Group] | None" = None,
    ) -> "tuple[APIToken, str]":
        """Create a new token. Returns (token_instance, raw_key).

        ``groups`` limits it to what those groups grant (token_groups.py);
        ``None`` doesn't limit it. Raises ``ValueError`` for groups this owner's
        token can't carry, an empty list included."""
        chosen = None if groups is None else list(groups)
        if chosen is not None:
            from .token_groups import groups_refusal

            refusal = groups_refusal(user, chosen, access_level)
            if refusal:
                raise ValueError(refusal)
        raw_key, prefix, hashed = cls._generate_raw_key()
        with transaction.atomic():
            token = cls.objects.create(
                user=user,
                name=name,
                prefix=prefix,
                hashed_key=hashed,
                description=description,
                expires_at=expires_at,
                token_type=token_type,
                access_level=access_level,
                group_limited=chosen is not None,
            )
            if chosen is not None:
                token.groups.set(chosen)
        return token, raw_key

    @classmethod
    def authenticate(cls, raw_key: str, *, allow_group_limited: bool = False) -> "tuple[Any, APIToken | None]":
        """Validate a raw key. Returns one of:

        * ``(user, token)`` — success
        * ``(None, found_token)`` — found, but expired, revoked, or belonging
          to a deactivated account. Callers can distinguish "credential was
          real but is no longer valid" from "credential is wrong" and surface a
          helpful error message instead of a generic "Invalid token."
          Ask ``found_token.rejection_reason()`` for which.
        * ``(None, None)`` — not found / wrong prefix / wrong hash.

        A group-limited token is refused (``(None, found_token)``) unless the
        caller passes ``allow_group_limited=True``, which promises that what
        follows asks Django permissions of the returned user, and not only
        ``is_staff`` (token_groups.py). The user then holds only what the
        token's groups grant.
        """
        if not raw_key or len(raw_key) < cls.PREFIX_LENGTH:
            return None, None
        prefix = raw_key[: cls.PREFIX_LENGTH]
        hashed = hashlib.sha256(raw_key.encode()).hexdigest()
        try:
            # No is_active=True filter — we want to distinguish "wrong key"
            # from "right key but revoked/expired" so the caller can produce
            # an actionable error message.
            token = cls.objects.select_related("user").get(prefix=prefix, hashed_key=hashed)
        except cls.DoesNotExist:
            return None, None
        if token.rejection_reason() is not None:
            # Found the token, but it's revoked/expired, or the account it
            # belongs to has been deactivated. Return without a user so the
            # caller can introspect the reason — and so NO surface (REST, MCP,
            # feeds, OAuth) can act as a deactivated account.
            return None, token
        if token.group_limited:
            from .token_groups import apply

            if not allow_group_limited or not apply(token):
                return None, token
        token.last_used_at = timezone.now()
        token.request_count = models.F("request_count") + 1
        token.save(update_fields=["last_used_at", "request_count"])
        return token.user, token


class RateLimitPolicy(models.Model):
    """The site's API rate limits as edited on /smallstack/api/limits/.

    One row at most. With none, ``SMALLSTACK_API_RATE_LIMITS`` (the shipped
    defaults) applies; saving the page writes this row, and *Reset to defaults*
    deletes it (rate_limits.py)."""

    enabled = models.BooleanField(default=True)
    read_per_minute = models.PositiveIntegerField(
        help_text="GET requests and read-only MCP tools a token may make each minute. 0 means no limit."
    )
    write_per_minute = models.PositiveIntegerField(
        help_text="Creates, updates, deletes and write MCP tools a token may make each minute. 0 means no limit."
    )
    staff_multiplier = models.PositiveSmallIntegerField(
        default=2, help_text="A staff account's tokens get this many times the limits."
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = "API rate limits"
        verbose_name_plural = "API rate limits"

    def __str__(self) -> str:
        return f"API rate limits: {self.read_per_minute} reads, {self.write_per_minute} writes a minute"


class RateLimitWindow(models.Model):
    """Requests one token made in one minute: the counter the limits check.

    ``key`` is ``token:<pk>:read`` or ``token:<pk>:write``; ``window`` is the
    minute (Unix time // 60). Bumped with an atomic UPDATE, so every server
    process shares the count. A key keeps a day of minutes (the Limits page
    reads the last hour); older ones are deleted as new minutes start."""

    key = models.CharField(max_length=64)
    window = models.PositiveIntegerField()
    count = models.PositiveIntegerField(default=0)
    rejected = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "window"], name="ratelimit_key_window")]
        indexes = [models.Index(fields=["window"], name="ratelimit_window")]

    def __str__(self) -> str:
        return f"{self.key} @ {self.window}: {self.count}"
