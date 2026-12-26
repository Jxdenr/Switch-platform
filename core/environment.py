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
import asyncio
import ipaddress
import socket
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


INTERNAL_REASON = ("That address is inside our own network (this server, a private or internal address), so we "
                   "don't call it. Use a public web address.")


def customer_url_problem(url):
    """Why we won't call this customer-supplied web address, or "" (#350). Portal users type these (Client
    HTTP endpoints, API key receipt / replies URLs, notification webhooks) and our server then calls them,
    so on live they may only reach public addresses: never this server, Docker services, private networks or
    the cloud metadata address. OUTBOUND_ALLOW_HOSTS still lets a carrier on a private link through. Test and
    local copies keep the stricter test-copy guard (outbound_allowed). SMPP and SIP have separate guards."""
    if not is_production():
        return "" if outbound_allowed(url) else blocked_reason(url)
    try:
        u = urlsplit((url or "").strip())
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return "That isn't a web address."
    if u.scheme not in ("http", "https") or not host:
        return "Use an http:// or https:// address."
    for allowed in settings.OUTBOUND_ALLOW_HOSTS:
        allowed = allowed.lower()
        if host == allowed or (allowed.startswith(".") and (host.endswith(allowed) or host == allowed[1:])):
            return ""
    try:
        infos = socket.getaddrinfo(host, port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return "We can't find that address. Check it's spelled right."
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            return INTERNAL_REASON
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            return INTERNAL_REASON
    return ""


VOICE_INTERNAL_REASON = ("That address is inside our own network (this switch, a private or internal address), so "
                         "calls can't be sent there or come from it. Use the other side's public IP or host name.")


def voice_address_problem(target):
    """Why a voice address a portal typed (Client termination IP, IVR SIP target, Supplier origination IP)
    isn't allowed on live, or "" (#355). Loopback, private, link-local and this switch's own IPs
    (VOICE_OWN_IPS) would let calls loop back into our FreeSWITCH or reach internal services.
    OUTBOUND_ALLOW_HOSTS is the explicit exception. A host name that doesn't resolve right now is allowed.
    Test and local copies are unchanged (CI and the pretend carriers use loopback)."""
    if not is_production():
        return ""
    host = _host_of(target)
    if not host:
        return ""  # the format check gives the message
    for allowed in settings.OUTBOUND_ALLOW_HOSTS:
        allowed = allowed.lower()
        if host == allowed or (allowed.startswith(".") and (host.endswith(allowed) or host == allowed[1:])):
            return ""
    own = set()
    for a in getattr(settings, "VOICE_OWN_IPS", []):
        try:
            own.add(ipaddress.ip_address(a))
        except ValueError:
            pass
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_UDP)
        except (socket.gaierror, UnicodeError, OSError):
            return ""
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0].split("%")[0]))
            except ValueError:
                return VOICE_INTERNAL_REASON
    for ip in addresses:
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global or ip in own:
            return VOICE_INTERNAL_REASON
    return ""


SMPP_INTERNAL_REASON = ("That SMPP address is inside our own network. Use the other side's public IP or host name.")


class SmppAddressError(ConnectionError):
    """A refused destination follows the link's usual disconnect and retry path."""


def _smpp_targets(host):
    """Resolve once and return only checked numeric targets, in resolver order."""
    if not is_production():
        return [host]
    name = host.strip().lower()
    for entry in settings.OUTBOUND_ALLOW_HOSTS:
        allowed = entry.lower()
        if name == allowed or (allowed.startswith(".") and (name.endswith(allowed) or name == allowed[1:])):
            return [host]
    own = set()
    for address in getattr(settings, "VOICE_OWN_IPS", []):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        own.add(getattr(ip, "ipv4_mapped", None) or ip)
    try:
        addresses = [ipaddress.ip_address(name)]
    except ValueError:
        infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
        addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    if not addresses:
        raise socket.gaierror("No addresses found for that SMPP host.")
    for address in addresses:
        ip = getattr(address, "ipv4_mapped", None) or address
        if not ip.is_global or ip.is_reserved or ip.is_multicast or ip in own:
            raise SmppAddressError(SMPP_INTERNAL_REASON)
    return list(dict.fromkeys(map(str, addresses)))


def smpp_host_problem(host):
    """Like voice, allow unresolved names on save. A connection always requires fresh DNS."""
    try:
        _smpp_targets(host)
    except SmppAddressError as exc:
        return str(exc)
    except (OSError, UnicodeError):
        return ""
    return ""


async def open_smpp_connection(host, port):
    if not outbound_allowed(host):
        raise ConnectionError(blocked_reason(host))
    targets = await asyncio.to_thread(_smpp_targets, host) if is_production() else [host]
    for index, target in enumerate(targets):
        try:
            return await asyncio.open_connection(target, port)
        except OSError:
            if index == len(targets) - 1:
                raise
