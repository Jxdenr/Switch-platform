"""Retry back-off as a database filter.

Every sender (HTTP forwarding, deliveries over SMPP binds, binds we make to a Client's server, receipts)
retries a failed item after a wait that doubles with each attempt. That wait used to be checked in Python
after reading the oldest N rows: when the oldest N were all failures still waiting (one Client's server
down for a while is enough), nothing newer was ever read, so every other Client's SMS stalled behind
them. `ready()` puts the wait in the query itself, so the rows read are the ones that can go now.
"""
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

    def skip(self, key):
        if key in self.down or self.count.get(key, 0) >= self.per_partner or self.spent.get(key, 0.0) >= self.budget:
            return True
        self._started[key] = time.monotonic()
        return False

    def done(self, key, network_failed=False):
        self.count[key] = self.count.get(key, 0) + 1
        started = self._started.pop(key, None)
        if started is not None:
            self.spent[key] = self.spent.get(key, 0.0) + max(0.0, time.monotonic() - started)
        if network_failed:
            self.down.add(key)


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
