"""Setup API keys: how a portal's own systems sign in to the setup API (/api/v1/).

Each key is made by the portal owner and works AS one of the portal's team logins, so it gets
exactly that login's areas and edit rights, inside that login's portal only. On top of that a key
is either read only or can make changes, and can be locked to IP addresses.

Keys are stored only as SHA-256 hashes: the full key is shown once, when it's made. This table is
platform-level (not TenantOwned) because a key is looked up before any portal is open, exactly like
the Claude connector's tokens.
"""
import hashlib
import secrets

from django.conf import settings
from django.db import models

from core.iplock import validate_ip_list

PREFIX = "ssk_"


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


class SetupKey(models.Model):
    tenant = models.ForeignKey("core.Tenant", on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="setup_keys",
                             help_text="The login this key works as. It gets that login's areas and edit rights.")
    name = models.CharField(max_length=80, help_text="What uses this key, e.g. \"Billing system\".")
    shown = models.CharField(max_length=16, help_text="The start of the key, so you can tell keys apart.")
    key_hash = models.CharField(max_length=64, unique=True)
    can_change = models.BooleanField(default=False, help_text="Off: the key can only read.")
    allowed_ips = models.CharField(max_length=500, blank=True, validators=[validate_ip_list],
                                   help_text="Optional. The key only works from these addresses. Blank = any.")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)
    last_ip = models.GenericIPAddressField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.shown}…)"

    @classmethod
    def issue(cls, **fields):
        """Make a key. Returns (key, raw value); the raw value is never stored."""
        raw = PREFIX + secrets.token_urlsafe(32)
        key = cls.objects.create(key_hash=digest(raw), shown=raw[:12], **fields)
        return key, raw

    @classmethod
    def find(cls, raw):
        if not raw or not raw.startswith(PREFIX):
            return None
        return (cls.objects.select_related("tenant", "user", "user__profile")
                .filter(key_hash=digest(raw), revoked_at__isnull=True).first())
