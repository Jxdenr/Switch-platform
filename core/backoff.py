"""Retry back-off as a database filter.

Every sender (HTTP forwarding, deliveries over SMPP binds, binds we make to a Client's server, receipts)
retries a failed item after a wait that doubles with each attempt. That wait used to be checked in Python
after reading the oldest N rows: when the oldest N were all failures still waiting (one Client's server
down for a while is enough), nothing newer was ever read, so every other Client's SMS stalled behind
them. `ready()` puts the wait in the query itself, so the rows read are the ones that can go now.
"""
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
