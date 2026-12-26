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
VAT_PERCENT = [MinValueValidator(0, "VAT can't be below 0%%."), MaxValueValidator(100, "VAT is a percentage up to 100.")]


def validate_email_list(value):
    """One or more email addresses, separated by commas (or semicolons, as Outlook copies them)."""
    from django.core.validators import validate_email
    bad = [a for a in re.split(r"[,;]", value or "") if a.strip() and not _is_email(a.strip(), validate_email)]
    if bad:
        raise ValidationError(f"Not an email address: {', '.join(a.strip() for a in bad[:3])}. "
                              "Separate several with commas, e.g. billing@acme.com, finance@acme.com.")


def _is_email(a, check):
    try:
        check(a)
        return True
    except ValidationError:
        return False


def validate_customer_url(value):
    """On live, refuse a customer web address that points inside our own network (#350, #352). A name that
    doesn't resolve right now is allowed on save (it is checked again every time we call it)."""
    from django.core.exceptions import ValidationError
    from core.environment import INTERNAL_REASON, customer_url_problem, is_production
    if not value or not is_production():
        return
    problem = customer_url_problem(value)
    if problem == INTERNAL_REASON or problem.startswith("Use an http"):
        raise ValidationError(problem)


def validate_voice_address(value):
    """On live, refuse a voice address inside our own network or this switch's own IP (#355)."""
    from django.core.exceptions import ValidationError
    from core.environment import voice_address_problem
    problem = voice_address_problem(str(value or "").strip())
    if problem:
        raise ValidationError(problem)


class SmppHostValidation:
    """Check the SMPP host in forms and direct saves, without changing field metadata."""

    def _validate_smpp_host(self):
        from core.environment import smpp_host_problem

        problem = smpp_host_problem(self.host)
        if problem:
            raise ValidationError({"host": problem})

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        if not exclude or "host" not in exclude:
            self._validate_smpp_host()

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if fields is None or "host" in fields:
            self._validate_smpp_host()
        return super().save(*args, **kwargs)
