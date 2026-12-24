"""Retry back-off as a database filter.

Every sender (HTTP forwarding, deliveries over SMPP binds, binds we make to a Client's server, receipts)
retries a failed item after a wait that doubles with each attempt. That wait used to be checked in Python
after reading the oldest N rows: when the oldest N were all failures still waiting (one Client's server
down for a while is enough), nothing newer was ever read, so every other Client's SMS stalled behind
them. `ready()` puts the wait in the query itself, so the rows read are the ones that can go now.
"""
import threading
import time
from datetime import timedelta

from django.db.models import Q


def ready(*, failed: Q, attempts: str, last: str, step: timedelta, max_attempts: int, now, fallback: str = ""):
    """Q for rows that are not failed, or failed and past their wait (step * 2**attempts after `last`).

    failed: Q matching the failed state. attempts/last: field names. fallback: field used when `last` is
    empty (e.g. received_at); with no fallback an empty `last` counts as ready."""
    q = ~failed
    for n in range(max_attempts + 1):
        cutoff = now - step * (2 ** n)
        due = Q(**{f"{last}__lte": cutoff})
        if fallback:
            due |= Q(**{f"{last}__isnull": True, f"{fallback}__lte": cutoff})
        else:
            due |= Q(**{f"{last}__isnull": True})
        q |= failed & Q(**{attempts: n}) & due
    return q


class Round:
    """One pass of a sender over many partners' URLs, done one request at a time.

    A partner whose server doesn't answer costs a full timeout (FORWARD_TIMEOUT, 10 s) per item, so 200
    queued items for one dead URL used to hold up every other partner's SMS, receipts and webhooks for over
    half an hour. Once a partner fails with a network error in this pass, the rest of its items wait for the
    next pass, and no partner gets more than `per_partner` items in one pass.

    A partner that answers, but slowly, is limited by time too (#365): once its requests in this pass have
    taken `budget` seconds (FORWARD_PASS_BUDGET, default 10), the rest of its items wait for the next pass.
    The time of a request is from `skip()` (called just before it) to `done()`."""

    def __init__(self, per_partner=25, budget=None):
        from django.conf import settings
        self.per_partner = per_partner
        self.budget = float(getattr(settings, "FORWARD_PASS_BUDGET", 10) if budget is None else budget)
        self.down, self.count, self.spent = set(), {}, {}
        self._started = {}
        self._lock = threading.Lock()  # deliver() runs partners side by side

    def skip(self, key):
        with self._lock:
            if (key in self.down or self.count.get(key, 0) >= self.per_partner
                    or self.spent.get(key, 0.0) >= self.budget):
                return True
            self._started[key] = time.monotonic()
            return False

    def done(self, key, network_failed=False):
        with self._lock:
            self.count[key] = self.count.get(key, 0) + 1
            started = self._started.pop(key, None)
            if started is not None:
                self.spent[key] = self.spent.get(key, 0.0) + max(0.0, time.monotonic() - started)
            if network_failed:
                self.down.add(key)


def deliver(items, key_of, send_one, rnd, workers=None):
    """Send `items` (already in fair order) with `send_one(item) -> network_failed`, through `rnd` (#372).

    Different partners go side by side, up to FORWARD_WORKERS at once; one partner's items always go one
    at a time and in order, with the Round rules (count, time budget, stop after a network failure) checked
    before each. Inside a database transaction (tests, or a caller holding one) everything runs on this
    thread, in order: other threads couldn't see uncommitted rows. Returns how many items were sent."""
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    from django.conf import settings
    from django.db import connection, connections

    workers = int(getattr(settings, "FORWARD_WORKERS", 4) if workers is None else workers)
    items = list(items)
    groups = {}
    for item in items:
        groups.setdefault(key_of(item), []).append(item)

    def partner(key, queue):
        sent = 0
        for item in queue:
            if rnd.skip(key):
                continue
            failed = send_one(item)
            rnd.done(key, bool(failed))
            sent += 1
        return sent

    if workers <= 1 or len(groups) <= 1 or connection.in_atomic_block:
        sent = 0
        for item in items:
            key = key_of(item)
            if rnd.skip(key):
                continue
            rnd.done(key, bool(send_one(item)))
            sent += 1
        return sent

    def run(key, queue, ctx):
        try:
            return ctx.run(partner, key, queue)
        finally:
            connections.close_all()  # this thread's own connections

    with ThreadPoolExecutor(max_workers=min(workers, len(groups))) as pool:
        futures = [pool.submit(run, key, queue, contextvars.copy_context()) for key, queue in groups.items()]
        return sum(f.result() for f in futures)



def host_of(url):
    from urllib.parse import urlparse
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def fair(qs, by, order, per=25, limit=200):
    """The first `limit` rows of `qs`, at most `per` for each value of `by`, taking every partner's oldest
    first in turn. Plain "oldest 200" let one partner with a backlog (a flood, or a server that's down) fill
    every pass, so nobody else's items were even looked at until that backlog cleared."""
    from django.db.models import F, Window
    from django.db.models.functions import RowNumber
    rank = Window(RowNumber(), partition_by=[F(by)], order_by=F(order).asc())
    return qs.annotate(turn=rank).filter(turn__lte=per).order_by("turn", order)[:limit]
