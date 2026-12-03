"""The one place the platform sends email from.

Every email (invoices, statements, login invites, password resets, alerts, tests) goes through
send(). It never raises: it returns a Result, and records the attempt in EmailLog so the master
admin's Email page shows what went out and what failed. Which provider is used is settings only
(EMAIL_PROVIDER in .env), so switching provider is a config change, not a code change.
"""
from dataclasses import dataclass
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from .models import EmailLog

CONSOLE = "django.core.mail.backends.console.EmailBackend"
OFF_ERROR = "Email isn't set up on this server yet (EMAIL_PROVIDER is off)."
PROVIDER_NAMES = {"postmark": "Postmark", "resend": "Resend", "smtp": "Your own mail server (SMTP)",
                  "off": "Off"}


@dataclass
class Result:
    ok: bool
    error: str = ""


def configured():
    """True when emails really leave the server (False when they're only printed to the log)."""
    return settings.EMAIL_BACKEND != CONSOLE


def from_address():
    return parseaddr(settings.DEFAULT_FROM_EMAIL)[1]


def status():
    """Plain facts for the Email page: what's set and what still looks wrong."""
    addr = from_address()
    domain = addr.rpartition("@")[2].lower()
    warnings = []
    if domain in ("", "example.com", "yourcompany.com"):
        warnings.append("The 'from' address is still a placeholder. Set DEFAULT_FROM_EMAIL to an address "
                        "on your own domain.")
    elif domain in ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com"):
        warnings.append(f"Sending 'from' a {domain} address through a sending service usually lands in spam "
                        "or is refused. Use an address on your own domain.")
    elif domain.endswith(".ovh.ca") or domain.endswith(".ovh.net"):
        warnings.append("The free OVH server name can't hold the email records (SPF/DKIM) that stop "
                        "spam filters. You'll need your own domain.")
    if settings.EMAIL_PROVIDER in settings.EMAIL_PRESETS and not settings.EMAIL_API_KEY:
        warnings.append("EMAIL_API_KEY is empty, so the provider will refuse to send.")
    return {"provider": settings.EMAIL_PROVIDER,
            "provider_name": PROVIDER_NAMES.get(settings.EMAIL_PROVIDER, settings.EMAIL_PROVIDER),
            "configured": configured(), "host": settings.EMAIL_HOST, "port": settings.EMAIL_PORT,
            "from": addr, "domain": domain, "warnings": warnings}


def send(kind, subject, to, text, html=None, attachments=(), reply_to=None, from_name=None, tenant=None,
         from_email=None):
    """Send one email. `to` is a list of addresses. Returns Result(ok, error); never raises.
    from_email overrides the whole sender (e.g. ALERT_FROM_EMAIL); from_name keeps our address under another name."""
    to = [a for a in (to or []) if a]
    if not to:
        return Result(False, "No email address to send to.")
    sender = from_email or (formataddr((from_name, from_address())) if from_name else settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, text, sender, to, reply_to=reply_to or None)
    if html:
        msg.attach_alternative(html, "text/html")
    for a in attachments:
        msg.attach(*a)
    row = dict(kind=kind, to=", ".join(to)[:300], subject=subject[:200], tenant=tenant)
    if not configured():
        msg.send()  # printed to the server log, so nothing is lost while email is off
        EmailLog.objects.create(status=EmailLog.OFF, error=OFF_ERROR, **row)
        return Result(False, OFF_ERROR)
    try:
        msg.send()
    except Exception as e:  # noqa: BLE001 - mail servers fail in many ways; record it and carry on
        error = f"{type(e).__name__}: {e}"[:300]
        EmailLog.objects.create(status=EmailLog.FAILED, error=error, **row)
        return Result(False, error)
    EmailLog.objects.create(status=EmailLog.SENT, **row)
    return Result(True)
