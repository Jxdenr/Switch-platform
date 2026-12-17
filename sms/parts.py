"""Long SMS (concatenated, sent in parts) to our numbers.

A Supplier sends a long SMS as several submit_sm, each with a user data header (or sar_ TLVs) saying
"part 2 of 3 of message 47". Each part is still its own record and is billed as one SMS, as the Supplier
bills us. But the Client should get ONE message, not three pieces with the header cut off:

* A part waits (waiting_parts) until every part of its message is in.
* The last one to arrive joins them: part 1 gets the full text in order and is passed on; the other parts
  point at it (joined_into) and are never sent on their own. Its delivery result is copied to them.
* If a part never comes, the ones we have go on as they are after SMS_PART_WAIT_SECONDS, so nothing is
  held for ever.
"""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

WAIT_SECONDS = getattr(settings, "SMS_PART_WAIT_SECONDS", 60)


def key(supplier_id, source, destination, ref, total):
    return f"{supplier_id or 0}:{source}:{destination}:{ref}:{total}"[:120]


def deliverable(now=None):
    """Filter for records that may be passed on now: not inside another record, and not still waiting
    for their other parts (unless the wait ran out)."""
    now = now or timezone.now()
    return Q(joined_into__isnull=True) & (Q(waiting_parts=False) | Q(received_at__lt=now - timedelta(seconds=WAIT_SECONDS)))


def hold(msg, ref, num, total):
    """Called for a stored part that is going to a Client. Joins the message if this was the last part."""
    from .models import Message
    if not total or total < 2 or not num or num > total:
        return msg
    msg.part_key = key(msg.supplier_id, msg.source, msg.destination, ref, total)
    msg.part_num, msg.part_total = num, total
    msg.waiting_parts = msg.status == Message.RECEIVED
    msg.save(update_fields=["part_key", "part_num", "part_total", "waiting_parts"])
    if not msg.waiting_parts:
        return msg
    with transaction.atomic():
        since = msg.received_at - timedelta(minutes=10)
        rows = list(Message.objects.select_for_update()
                    .filter(part_key=msg.part_key, received_at__gte=since, waiting_parts=True, joined_into__isnull=True)
                    .order_by("part_num", "received_at"))
        first = {}
        for r in rows:
            first.setdefault(r.part_num, r)  # a part sent twice: the first copy counts
        if set(first) != set(range(1, total + 1)):
            return msg
        lead = first[1]
        lead.body = "".join(first[n].body for n in range(1, total + 1))
        lead.waiting_parts = False
        lead.save(update_fields=["body", "waiting_parts"])
        # Every other part (and any part sent twice) is passed on inside part 1.
        Message.objects.filter(pk__in=[r.pk for r in rows if r.pk != lead.pk]).update(
            joined_into=lead, waiting_parts=False)
    return Message.objects.get(pk=msg.pk)


def copy_result(msg_id, fields):
    """The joined record's delivery result also stands for the parts inside it."""
    from .models import Message
    Message.objects.filter(joined_into_id=msg_id).update(**fields)


def sms_ready(now):
    """Received SMS, or failed ones whose retry wait (2^attempts minutes) is over."""
    from core.backoff import ready
    from .models import Message
    return ready(failed=Q(status=Message.FAILED), attempts="forward_attempts", last="last_attempt_at",
                 fallback="received_at", step=timedelta(minutes=1), max_attempts=settings.FORWARD_MAX_ATTEMPTS, now=now)
