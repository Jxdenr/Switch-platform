"""Sign-in records for the Claude connector (OAuth 2.1, as Claude's custom connectors use it).

Claude registers itself as a client (dynamic client registration), the person signs in with their
normal portal login and presses Allow, and Claude gets a short-lived access token plus a refresh
token. Tokens and codes are stored only as SHA-256 hashes, so a database copy can't be used to
sign in. Each token belongs to one login, so it only ever reaches that login's portal, with that
login's rights.

These tables are platform-level (not TenantOwned): a token is looked up before any portal is open.
"""
import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

ACCESS_LIFETIME = timedelta(hours=1)
REFRESH_LIFETIME = timedelta(days=30)
CODE_LIFETIME = timedelta(minutes=10)


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def new_secret(prefix):
    return f"{prefix}_{secrets.token_urlsafe(32)}"


class Client(models.Model):
    """An app that registered to use the connector (normally Claude)."""

    client_id = models.CharField(max_length=80, unique=True)
    name = models.CharField(max_length=120, blank=True)
    redirect_uris = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name or self.client_id


class AuthCode(models.Model):
    """One-time code handed to Claude after the person presses Allow. Swapped for tokens once."""

    code_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    redirect_uri = models.CharField(max_length=500)
    read_only = models.BooleanField(default=False)
    code_challenge = models.CharField(max_length=128)
    scope = models.CharField(max_length=200, blank=True)
    expires_at = models.DateTimeField()
    used = models.BooleanField(default=False)


class Grant(models.Model):
    """One connection: a login allowed an app in. Revoking it signs that app out for good."""

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="grants")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="claude_grants")
    tenant = models.ForeignKey("core.Tenant", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    read_only = models.BooleanField(default=False)  # chosen on the Allow page

    class Meta:
        ordering = ["-created_at"]

    @property
    def active(self):
        return self.revoked_at is None


class Token(models.Model):
    ACCESS, REFRESH = "access", "refresh"

    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, related_name="tokens")
    kind = models.CharField(max_length=7, choices=[(ACCESS, "Access"), (REFRESH, "Refresh")])
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used = models.BooleanField(default=False)  # refresh tokens are single use (rotated)

    @classmethod
    def issue(cls, grant):
        """A new access + refresh pair for this connection. Returns the raw values (shown once)."""
        access, refresh = new_secret("swa"), new_secret("swr")
        now = timezone.now()
        cls.objects.bulk_create([
            cls(grant=grant, kind=cls.ACCESS, token_hash=digest(access), expires_at=now + ACCESS_LIFETIME),
            cls(grant=grant, kind=cls.REFRESH, token_hash=digest(refresh), expires_at=now + REFRESH_LIFETIME)])
        cls.objects.filter(grant=grant, expires_at__lt=now).delete()
        return access, refresh

    @classmethod
    def find(cls, raw, kind):
        t = (cls.objects.select_related("grant", "grant__user", "grant__tenant", "grant__client")
             .filter(token_hash=digest(raw or ""), kind=kind).first())
        if not t or t.expires_at <= timezone.now() or t.grant.revoked_at:
            return None
        return t
