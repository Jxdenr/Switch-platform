"""Delivery receipts back to Suppliers, for SMS they sent to our numbers over our SMPP server.

Only when the SMS asked for one (registered_delivery) and the Supplier's account has "Send them delivery
receipts" on. The receipt goes back as a deliver_sm on any of that login's binds that can receive
(transceiver or receiver), in whichever SMPP process holds it:

* DELIVRD: the Client took the SMS (their deliver_sm_resp 0x00, or HTTP 2xx).
* UNDELIV: no Client has the number, it was blocked, or every delivery try failed.
* EXPIRED: the Client didn't take it within SMS_DELIVERY_TIMEOUT_HOURS (sms/expiry.py).

The message id in the receipt is the one we gave in submit_sm_resp. A receipt nobody confirms is tried
again (up to MAX_ATTEMPTS), then left as failed.
"""
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

MAX_ATTEMPTS = 3
LOOK_BACK = timedelta(hours=48)  # receipts for older SMS aren't worth sending


def final_q():
    from .models import Message
    return (Q(status__in=[Message.FORWARDED, Message.NO_ROUTE, Message.BLOCKED])
            | Q(status=Message.FAILED, forward_attempts__gte=settings.FORWARD_MAX_ATTEMPTS)
            | Q(status=Message.FAILED, client_code="net:nobind"))


def claim(user_id, limit=50):
    """Receipts due on this SMPP login, marked as being sent so no other process sends them too.
    Returns [(message pk, deliver_sm body)]."""
    from crm.models import SmppUser
    from wholesale.pdu import build_receipt
    from .models import Message
    u = SmppUser.objects.select_related("account").filter(pk=user_id).first()
    if not u or not u.account.send_receipts:
        return []
    now = timezone.now()
    qs = (Message.objects.filter(smpp_user_id=user_id, registered_delivery=True, receipt_state="",
                                 received_at__gte=now - LOOK_BACK, supplier_code="smpp:0x00")
          .filter(final_q()).order_by("received_at")[:limit])
    out = []
    for m in qs:
        if not Message.objects.filter(pk=m.pk, receipt_state="").update(
                receipt_state="sending", receipt_attempts=m.receipt_attempts + 1):
            continue  # another process took it
        ok = m.status == Message.FORWARDED
        stat, err = ("DELIVRD", "000") if ok else (
            ("EXPIRED", "001") if m.client_code == "net:expired" else ("UNDELIV", "001"))
        done = m.forwarded_at or m.last_attempt_at or m.received_at
        out.append((m.pk, build_receipt(m.source, m.destination, str(m.uuid), stat, err, m.received_at, done,
                                        m.body)))
    return out


def result(msg_pk, ok):
    """Their answer to a receipt (or none in time)."""
    from .models import Message
    m = Message.objects.filter(pk=msg_pk).values("receipt_attempts").first()
    if not m:
        return
    if ok:
        state = "sent"
    else:
        state = "" if m["receipt_attempts"] < MAX_ATTEMPTS else "failed"
    Message.objects.filter(pk=msg_pk).update(receipt_state=state)
