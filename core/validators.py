"""Checks for connection settings that go straight to the switch.

A typo here doesn't show an error anywhere else: the bind just never comes up, or sends nothing.
So the form refuses it, with an example of what's expected.
"""
import ipaddress
import re

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*\.?$")


def validate_host(value):
    """An IP address (IPv4 or IPv6) or a host name. No http://, port, spaces or slashes."""
    v = (value or "").strip()
    try:
        ipaddress.ip_address(v)
        return
    except ValueError:
        pass
    looks_like_ip = re.fullmatch(r"[\d.]+", v) is not None
    if looks_like_ip or not _HOSTNAME.match(v):
        raise ValidationError("Enter an IP address or host name only, e.g. 203.0.113.10 or smpp.example.com. "
                              "No http://, :port, spaces or slashes (the port has its own box).")


PORT = [MinValueValidator(1, "Ports go from 1 to 65535. SMPP is usually 2775."),
        MaxValueValidator(65535, "Ports go from 1 to 65535. SMPP is usually 2775.")]
AT_LEAST_ONE = [MinValueValidator(1, "Must be at least 1. 0 would stop all sending on this connection.")]
NOT_NEGATIVE = [MinValueValidator(0, "Prices can't be below zero.")]
PERCENT = [MaxValueValidator(100, "A percentage goes up to 100.")]
