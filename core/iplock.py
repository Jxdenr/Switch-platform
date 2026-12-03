"""IP locks: optional lists of addresses a login, bind or API key may be used from.

A list is comma separated (spaces and new lines also work). Each entry is one address
(203.0.113.10) or a range in CIDR form (203.0.113.0/24). A blank list means any address,
which is the default everywhere: nothing is locked unless someone fills a list in.
"""
import ipaddress
import re

from django.core.exceptions import ValidationError

HELP = ("Optional. Only allow these IP addresses, separated by commas. A range like 203.0.113.0/24 "
        "works too. Leave blank to allow any address.")


def entries(spec):
    return [x for x in re.split(r"[\s,;]+", spec or "") if x]


def ip_allowed(spec, ip):
    """True when `spec` is blank or `ip` matches one of its addresses or ranges."""
    items = entries(spec)
    if not items:
        return True
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return False
    for item in items:
        try:
            if addr in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            if item == ip:
                return True
    return False


def validate_ip_list(spec):
    bad = []
    for item in entries(spec):
        try:
            ipaddress.ip_network(item, strict=False)
        except ValueError:
            bad.append(item)
    if bad:
        raise ValidationError(f"Not an IP address or range: {', '.join(bad)}. "
                              f"Use addresses like 203.0.113.10 or ranges like 203.0.113.0/24.")


def tidy(spec):
    return ", ".join(entries(spec))
