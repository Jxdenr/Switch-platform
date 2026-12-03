"""Which copy of the switch this is (local, test or live), and the guard that keeps test copies
away from real carriers, customers and inboxes.

APP_ENV in .env picks the environment:
  production  the live switch. Everything goes out as configured. (Default when DEBUG=0.)
  staging     the test server. Same code and setup as live, but nothing leaves it except to hosts
              listed in OUTBOUND_ALLOW_HOSTS, and every email goes to EMAIL_REDIRECT_TO.
  local       a developer's own computer. Same guard as staging. (Default when DEBUG=1.)

Why the guard matters: a test copy often holds the same SMSC and vendor logins as live. If it
binds to a carrier with them, most carriers allow one bind per login, so the test copy can knock
the live bind off or take half its traffic. It would also forward test SMS to real client
endpoints and email real invoices. So outside production every outbound connection is checked here.
"""
import ipaddress
from urllib.parse import urlsplit

from django.conf import settings

LABELS = {"production": "LIVE", "staging": "TEST", "local": "LOCAL"}


def env():
    return settings.APP_ENV


def is_production():
    return settings.APP_ENV == "production"


def label():
    return LABELS.get(settings.APP_ENV, settings.APP_ENV.upper())


def _host_of(target):
    target = (target or "").strip()
    try:
        return str(ipaddress.ip_address(target.strip("[]")))  # bare IP, including IPv6
    except ValueError:
        pass
    try:
        return (urlsplit(target if "//" in target else "//" + target).hostname or "").lower()
    except ValueError:
        return ""


def outbound_allowed(target):
    """True if this copy may connect to `target` (a hostname, IP, or URL).

    Live: always. Test and local: only to this machine, private network addresses, Docker service
    names (no dot, e.g. `jasmin`), names ending .test/.example/.invalid/.localhost, and the hosts
    in OUTBOUND_ALLOW_HOSTS (exact names, or `.example.com` for a domain and its subdomains)."""
    if is_production():
        return True
    host = _host_of(target)
    if not host:
        return False
    for allowed in settings.OUTBOUND_ALLOW_HOSTS:
        allowed = allowed.lower()
        if host == allowed or (allowed.startswith(".") and (host.endswith(allowed) or host == allowed[1:])):
            return True
    if host == "localhost" or "." not in host and ":" not in host:
        return True
    if host.rsplit(".", 1)[-1] in ("test", "example", "invalid", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def blocked_reason(target):
    return (f"{label()} copy: not sent to {_host_of(target) or target!r}. Test copies only connect to "
            f"addresses in OUTBOUND_ALLOW_HOSTS so they never reach real carriers or customers.")
