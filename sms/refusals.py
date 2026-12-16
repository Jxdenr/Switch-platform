"""Traffic we send back to suppliers: the code we answer, and counting it cheaply.

A supplier that sends us a whole country's traffic (a "full destination stream") expects us to take
only the numbers that are ours and refuse the rest fast, with a code their system reads as "try the
next route". So:

* the code is a setting on the supplier (crm.Account.send_back_*), since systems differ on which codes
  make them re-route;
* a refusal costs two indexed reads (the login and the number) and no write: refusals are counted in
  memory and added to SentBack every few seconds, per supplier, country, way and code.
"""
import logging
import threading
import time

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

logger = logging.getLogger(__name__)

FLUSH_SECONDS = 5
COUNTRIES_SECONDS = 600

_lock = threading.Lock()
_pending = {}  # (tenant id, day, supplier id, country, channel, code) -> count
_last_flush = time.monotonic()
_prefixes = (0.0, {})  # (when read, {dial prefix: ISO code})


def smpp_code(supplier):
    """e.g. "smpp:0x0B". A custom code is the supplier's own hex value; anything unreadable falls back to 0x0B."""
    from core.codes import smpp_key
    value = getattr(supplier, "send_back_smpp", "") or "0x0B"
    if value == "custom":
        value = (getattr(supplier, "send_back_smpp_custom", "") or "").strip()
    try:
        n = int(value, 16)
    except ValueError:
        n = 0
    return smpp_key(n if 0 < n <= 0xFFFFFFFF else 0x0B)


def http_code(supplier):
    return f"http:{getattr(supplier, 'send_back_http', None) or 404}"


def sip_code(supplier, default=404):
    return getattr(supplier, "send_back_sip", None) or default


def code_for(supplier, channel):
    return http_code(supplier) if channel == "http" else smpp_code(supplier)


def _prefix_map():
    """{dial prefix: ISO code}, read from the country list and kept for COUNTRIES_SECONDS. Shared codes
    (+1, +44, +7...) go to the main country, as wholesale.engine.lookup does without network data."""
    global _prefixes
    at, found = _prefixes
    if found and time.monotonic() - at < COUNTRIES_SECONDS:
        return found
    from core.models import Country
    from wholesale.engine import EXTRA_PREFIXES, MAIN_COUNTRY_FOR_CODE
    by_code = {}
    for c in Country.objects.exclude(dial_code="").only("name", "iso2", "dial_code"):
        for code in [c.dial_code, *EXTRA_PREFIXES.get(c.iso2, ())]:
            by_code.setdefault(code, []).append(c)
    found = {}
    for code, cs in by_code.items():
        main = MAIN_COUNTRY_FOR_CODE.get(code)
        pick = next((c for c in cs if c.iso2 == main), None) or sorted(cs, key=lambda c: c.name)[0]
        found[code] = pick.iso2
    _prefixes = (time.monotonic(), found)
    return found


def country_of(number):
    """ISO code of the country an international number belongs to, "" if unknown."""
    try:
        found = _prefix_map()
    except Exception:
        logger.exception("Couldn't read the country list")
        return ""
    for i in range(min(len(number), 7), 0, -1):
        iso = found.get(number[:i])
        if iso:
            return iso
    return ""


def note(*, tenant_id, supplier_id, number, channel, code, now=False):
    """Count one refusal. `now` writes it at once (HTTP and calls, which arrive in web processes with no
    timer); otherwise it's added with the others every FLUSH_SECONDS (the SMPP server also flushes on a timer)."""
    key = (tenant_id, timezone.now().date(), supplier_id, country_of(number), channel, code)
    with _lock:
        _pending[key] = _pending.get(key, 0) + 1
    if now or time.monotonic() - _last_flush >= FLUSH_SECONDS:
        flush()


def flush():
    """Write the counts kept in memory. Never raises: these are statistics, the refusal already happened."""
    global _last_flush
    with _lock:
        items = list(_pending.items())
        _pending.clear()
        _last_flush = time.monotonic()
    for key, n in items:
        try:
            _add(key, n)
        except Exception:
            logger.exception("Couldn't count %s refusals for %s", n, key)


def _add(key, n):
    from .models import SentBack
    tenant_id, day, supplier_id, country, channel, code = key
    where = dict(tenant_id=tenant_id, day=day, supplier_id=supplier_id, country=country, channel=channel, code=code)
    rows = SentBack.unscoped.filter(**where)
    if rows.update(count=F("count") + n):
        return
    try:
        with transaction.atomic():
            SentBack.unscoped.create(count=n, **where)
    except IntegrityError:  # another process made the row a moment ago
        rows.update(count=F("count") + n)


def forget():
    """Drop what's kept in memory (tests)."""
    global _prefixes
    with _lock:
        _pending.clear()
    _prefixes = (0.0, {})


def totals(channel, start, end):
    """Rows for the stats pages: what we sent back between two times, per supplier, country and code,
    biggest first. Counted per UTC day, so a range is widened to whole days."""
    from datetime import timezone as tz

    from django.db.models import Sum

    from core.models import Country
    from .models import SentBack
    flush()  # include this process's last few seconds
    rows = list(SentBack.objects.filter(channel=channel, day__gte=start.astimezone(tz.utc).date(),
                                        day__lte=end.astimezone(tz.utc).date())
                .values("supplier_id", "supplier__title", "country", "code").annotate(n=Sum("count"))
                .order_by("-n", "supplier__title", "country"))
    names = dict(Country.objects.exclude(iso2="").values_list("iso2", "name"))
    for r in rows:
        r["country_name"] = names.get(r["country"], "Unknown country")
    return rows
