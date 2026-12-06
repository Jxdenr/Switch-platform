"""Time zones a portal can pick, and switching the current one for a portal."""
import zoneinfo
from functools import lru_cache

from django.conf import settings
from django.utils import timezone


@lru_cache(maxsize=1)
def choices():
    """[(name, label)]: every real place-based zone (Europe/London...), plus UTC."""
    names = sorted(z for z in zoneinfo.available_timezones()
                   if "/" in z and not z.startswith(("Etc/", "SystemV/", "US/", "posix/", "right/")))
    return [("UTC", "UTC")] + [(z, z.replace("_", " ")) for z in names]


def zone_of(tenant):
    name = getattr(tenant, "time_zone", "") or settings.TIME_ZONE
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return zoneinfo.ZoneInfo(settings.TIME_ZONE)


def portal_time(tenant):
    """Run with the portal's time zone as the current one (what its people see on screen)."""
    return timezone.override(zone_of(tenant))


def billing_zone(account):
    """The zone an account's invoices and statements are cut on: its own billing time zone (UTC unless
    its contract says otherwise), whatever zone the portal's screens use."""
    try:
        return zoneinfo.ZoneInfo(getattr(account, "billing_time_zone", "") or "UTC")
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return zoneinfo.ZoneInfo("UTC")


def billing_time(account):
    """Run with the account's billing time zone as the current one. Restores the previous zone after."""
    return timezone.override(billing_zone(account))


def zone_label(zone):
    name = str(zone)
    return "UTC" if name == "UTC" else name.replace("_", " ")
