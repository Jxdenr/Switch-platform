"""A few seconds' memory, per process, of settings read for every single message.

Taking one SMS used to read the same login, customer, rates, rules and routes from the database every time:
about 20 queries per message, which held one busy SMPP connection to about 50 messages a second. Those rows
change rarely (someone edits a rate or a rule), so each answer is kept for HOT_CACHE_SECONDS (default 5): an
edit reaches traffic within that time. Money, credit, caps and the message itself are never cached.

Keys include the current portal, so one portal's answer is never used for another. Cached values are shared:
callers must only read them.
"""
import time

from django.conf import settings

_store = {}
MAX_ENTRIES = 50000


def cached(name, key, loader, seconds=None, shared=False):
    """loader() once per `seconds` for (name, key). shared: the same for every portal (platform data)."""
    ttl = settings.HOT_CACHE_SECONDS if seconds is None else seconds
    if not ttl or not settings.HOT_CACHE_SECONDS:
        return loader()
    if not shared:
        from core.tenancy import current
        key = (current(), key)
    k, now = (name, key), time.monotonic()
    hit = _store.get(k)
    if hit and hit[0] > now:
        return hit[1]
    value = loader()
    if len(_store) > MAX_ENTRIES:
        _store.clear()
    _store[k] = (now + ttl, value)
    return value


def clear():
    _store.clear()
