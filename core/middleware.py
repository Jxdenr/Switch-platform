"""Per-request portal selection and the two-factor gate.

Order in settings.MIDDLEWARE: after AuthenticationMiddleware and Django's
LoginRequiredMiddleware (which turns away anonymous users from every page that isn't
explicitly marked @login_not_required).
"""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.utils import timezone
from urllib.parse import quote

from . import tenancy
from .security import client_ip, login_ip_ok, needs_2fa
from .timezones import zone_of

# Paths a signed-in user who still has to set up two-factor may open.
SETUP_PATHS = ("/account/security/", "/logout/", "/static/", "/help.js")
TERMS_PATHS = ("/terms/", "/logout/", "/static/", "/help.js")


class TenantMiddleware:
    """Opens exactly one portal for the request (or none), and closes it afterwards."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        request.tenant = None
        value = tenancy.DENY
        if user.is_authenticated:
            if user.is_superuser:
                # Platform admins see no portal's data in the app. Django's own admin (off unless
                # DJANGO_ADMIN=1) is a raw database tool and reaches every portal.
                if settings.DJANGO_ADMIN_ENABLED and request.path.startswith("/admin/"):
                    value = tenancy.ALL
            else:
                p = getattr(user, "profile", None)
                t = p.tenant if p else None
                if not t or not t.active:
                    logout(request)
                    messages.error(request, "This portal is suspended. Please contact your provider."
                                   if t else "This login isn't linked to a portal.")
                    return redirect(settings.LOGIN_URL)
                if p.allowed_ips and not login_ip_ok(user, client_ip(request)):
                    # Signed in from an approved address, now somewhere else: end the session.
                    logout(request)
                    messages.error(request, "This login can only be used from approved IP addresses.")
                    return redirect(settings.LOGIN_URL)
                request.tenant = t
                value = t.pk
        token = tenancy.activate(value)
        # Days and months (dashboards, records, statements) follow the portal's own time zone.
        zone = zone_of(request.tenant) if request.tenant else None
        if zone:
            timezone.activate(zone)
        try:
            response = self.get_response(request)
        finally:
            tenancy.deactivate(token)
            timezone.deactivate()
        if getattr(response, "streaming", False):
            response.streaming_content = _in_portal(response.streaming_content, value, zone)
        return response


def _in_portal(iterable, value, zone=None):
    """Streamed responses (CSV exports) run their queries after the view returns."""
    token = tenancy.activate(value)
    if zone:
        timezone.activate(zone)
    try:
        yield from iterable
    finally:
        tenancy.deactivate(token)
        timezone.deactivate()


class TwoFactorSetupMiddleware:
    """Anyone who must use two-factor and hasn't set it up yet can only reach the setup page."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (user.is_authenticated and needs_2fa(user) and not _has_2fa(user)
                and not request.path.startswith(SETUP_PATHS)):
            return redirect("/account/security/?setup=1")
        return self.get_response(request)


def _has_2fa(user):
    p = getattr(user, "profile", None)
    return bool(p and p.totp_enabled)


class TermsMiddleware:
    """Portal logins agree to the current Terms and Conditions once (and again when they change) before
    using the portal. Platform admins and machine endpoints (API, ingest) are not affected."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .terms import needs_terms
        if needs_terms(request.user) and not request.path.startswith(TERMS_PATHS) \
                and not request.path.startswith(("/api/", "/ingest/", "/health/")):
            return redirect(f"/terms/?next={quote(request.get_full_path(), safe='/')}")
        return self.get_response(request)


class SearchQueryMiddleware:
    """Remove NUL characters from every filter and search value of a portal page before it reaches database
    queries (PostgreSQL can't take them; #185, #386). Machine endpoints (/api/, /ingest/, /health/) are left
    alone: they refuse bad input themselves with a clear answer."""

    MACHINE = ("/api/", "/ingest/", "/health/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith(self.MACHINE) and any(
                "\x00" in v for _, values in request.GET.lists() for v in values):
            query = request.GET.copy()
            for key, values in request.GET.lists():
                query.setlist(key, [v.replace("\x00", "") for v in values])
            request.GET = query
        return self.get_response(request)
