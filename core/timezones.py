"""Time zones a portal can pick, and switching the current one for a portal."""
import zoneinfo
from contextlib import contextmanager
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


@contextmanager
def portal_time(tenant):
    """Run with the portal's time zone as the current one (days, months, invoice periods)."""
    timezone.activate(zone_of(tenant))
    try:
        yield
    finally:
        timezone.deactivate()
