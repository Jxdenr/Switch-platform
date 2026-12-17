"""SMS for our numbers that no Client took in time: given up, so they stop waiting forever.

A Client whose server stays down, or who never binds to us, would otherwise keep its SMS as "Received"
for ever: nothing final in the records, and the Supplier never hears back. After
SMS_DELIVERY_TIMEOUT_HOURS (default 24, well inside the 48 hours receipts look back) they are marked
failed with the code net:expired, so the Supplier gets an EXPIRED receipt (if they asked for one) and the
records say why. The wholesale side does the same in wholesale.engine.expire_unanswered.
"""
import time
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

EVERY = 60  # seconds between sweeps; the query is cheap but needn't run on every pass
_last = [0.0]


def expire_waiting(now=None, force=False):
    """Give up on SMS still waiting for a Client after the timeout. Returns how many."""
    if not force and time.monotonic() - _last[0] < EVERY:
        return 0
    _last[0] = time.monotonic()
    from .models import Message
    now = now or timezone.now()
    hours = settings.SMS_DELIVERY_TIMEOUT_HOURS
    if hours <= 0:
        return 0
    waiting = (Message.unscoped.filter(received_at__lt=now - timedelta(hours=hours),
                                       forward_attempts__lt=settings.FORWARD_MAX_ATTEMPTS)
               .filter(Q(status=Message.RECEIVED) | Q(status=Message.FAILED))
               .exclude(client_code="net:nobind"))
    # Parts inside a joined SMS have the same age, so they go with it in the same update.
    return waiting.update(status=Message.FAILED, forward_attempts=settings.FORWARD_MAX_ATTEMPTS,
                          client_code="net:expired", last_attempt_at=now,
                          last_error=f"The Client didn't take it within {hours} hours, so we stopped trying "
                                     "(their server was down or they never connected)")
