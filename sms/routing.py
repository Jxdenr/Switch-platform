"""Inbound SMS: record, route to the allocated client, and deliver it over HTTP or SMPP.

Jasmin receives the SMS from the supplier (over the supplier's SMPP bind) and posts it to
/ingest/jasmin/. `receive()` stores it and works out the client; `forward()` pushes it to
the client's endpoint. `manage.py forward_pending` retries failures.
"""
import hashlib
import json
import logging

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.tenancy import use_tenant
from crm.models import HttpUser, SmppUser, Smsc
from inventory.models import Allocation, Number
from inventory.services import destination_ok, normalise
from . import refusals
from .models import BlockRule, Message

logger = logging.getLogger(__name__)

# What we answer a supplier, per way in. Our own SMPP server and the HTTP bind can refuse an SMS for a
# number that isn't ours, with the code set on the supplier (see refusals.py); Jasmin (binds where we
# connect out to the supplier) has already answered deliver_sm_resp 0x00 before we see the message, so
# there we can only record that.
ACCEPTED = {"smpp": "smpp:0x00", "jasmin": "smpp:0x00", "http": "http:200"}
NOT_OURS = {"smpp": "smpp:0x0B", "jasmin": "smpp:0x00", "http": "http:404"}  # used when the supplier is unknown


def _rates_for(allocation, number):
    """Pick the rate row: allocation terms if set, else the first slot."""
    group = number.billing_group
    group_rates = list(group.rates.filter(channel="sms").select_related("payment_terms"))
    alloc_rates = list(allocation.rates.select_related("payment_terms")) if allocation else []
    terms = allocation.payment_terms if allocation else None

    def pick(rows):
        if not rows:
            return None
        if terms:
            for r in rows:
                if r.payment_terms_id == terms.pk:
                    return r
        return rows[0]

    gr, ar = pick(group_rates), pick(alloc_rates)
    rate_in = gr.rate_in if gr else 0
    rate_out = ar.rate_out if ar else (gr.rate_out if gr else 0)
    currency = None
    if not gr:
        # No rate on the billing group: use the agreed rate cards (the Supplier's for money in, the
        # Client's for money out), so a full-stream country is priced from the first SMS.
        from inventory import ratecards
        card_in = ratecards.price(group.supplier_id, ratecards.IN, group.country_id, number.number)
        if card_in:
            rate_in, currency = card_in
        if not ar and allocation:
            card_out = ratecards.price(allocation.client_id, ratecards.OUT, group.country_id, number.number)
            if card_out and (currency is None or card_out[1] == currency):
                rate_out = card_out[0]
    terms_label = (terms or (gr.payment_terms if gr else None))
    return rate_in, rate_out, terms_label.title if terms_label else "", currency  # terms: the short name, e.g. 30/45


@transaction.atomic
def receive(*, source, destination, body, origin_connector="", smpp_username="", received_at=None,
            source_ton=None, source_npi=None, dest_ton=None, dest_npi=None, registered_delivery=False,
            http_user: HttpUser | None = None, channel="", part_ref=None, part_num=None, part_total=None,
            jasmin_id=""):
    """Store and route one inbound SMS. `channel` is how it reached us ("smpp" = our SMPP server,
    "jasmin", "http"); it decides msg.supplier_code, the code the caller must answer the supplier with.
    part_*: one part of a long SMS; the Client gets the whole text once every part is in (sms/parts.py)."""
    channel = channel or ("http" if http_user else "smpp")
    dest = normalise(destination)
    # PostgreSQL can't store NUL in text: one such SMS (a raw byte from a partner's platform) used to fail the
    # whole request, and the Supplier would resend it forever.
    body, source = (body or "").replace("\0", ""), (source or "").replace("\0", "")
    msg = Message(received_at=received_at or timezone.now(), source=source[:32], destination=dest,
                  body=body, source_ton=source_ton, source_npi=source_npi, dest_ton=dest_ton,
                  dest_npi=dest_npi, registered_delivery=registered_delivery)

    # Which supplier bind did it arrive on? That decides the portal.
    if http_user:
        msg.http_user, msg.supplier = http_user, http_user.account
    elif smpp_username:
        msg.smpp_user = SmppUser.objects.filter(username=smpp_username).select_related("account").first()
        msg.supplier = msg.smpp_user.account if msg.smpp_user else None
    if not msg.supplier and origin_connector.startswith("smsc") and origin_connector[4:].isdigit():
        msg.smsc = Smsc.objects.filter(pk=int(origin_connector[4:])).select_related("account").first()
        msg.supplier = msg.smsc.account if msg.smsc else None

    number = Number.objects.select_related("billing_group__supplier", "billing_group__currency").filter(number=dest).first()
    if number and not destination_ok(destination):
        number = None  # letters or junk in the number: not ours, never a different number we hold (#378)
    if msg.supplier and number and number.tenant_id != msg.supplier.tenant_id:
        number = None  # another portal's number: never route across portals
    tenant_id = msg.supplier.tenant_id if msg.supplier else (number.tenant_id if number else None)
    if tenant_id is None:
        # Arrived on no bind we know, for no number we know. Nobody to show it to: log and drop.
        logger.warning("Dropped SMS from unknown bind %r to unknown number %s", smpp_username or origin_connector, dest)
        msg.supplier_code = NOT_OURS[channel]
        return msg
    with use_tenant(tenant_id):
        msg.tenant_id = tenant_id
        msg.supplier_code = ACCEPTED[channel]
        if not number and channel != "jasmin":
            return _send_back(msg, channel, dest, body)
        if not number:
            msg.supplier_code = NOT_OURS[channel]
        if channel == "jasmin" and jasmin_id:
            # Bound the index key without truncating the connector or callback ID.
            identity = json.dumps([origin_connector, smpp_username, jasmin_id])
            msg.jasmin_replay_key = hashlib.sha256(identity.encode()).hexdigest()
            matches = Message.objects.filter(tenant_id=tenant_id, jasmin_replay_key=msg.jasmin_replay_key)
            previous = matches.first()
            if previous is not None:
                return previous
            try:
                # Roll back just this attempt if a simultaneous callback wins the insert.
                with transaction.atomic():
                    msg = _route(msg, number, dest, body, channel)
            except IntegrityError:
                previous = matches.first()
                if previous is None:
                    raise
                return previous
        else:
            msg = _route(msg, number, dest, body, channel)
        if part_total and msg.pk and msg.client_id:
            from . import parts
            msg = parts.hold(msg, part_ref, part_num, part_total)
        return msg


def _send_back(msg, channel, dest, body, number=None):
    """Refuse an SMS with the supplier's own send-back code and count it. Stored as a No route record only
    if the supplier keeps a record of what's sent back; otherwise nothing is written for it here."""
    msg.supplier_code = refusals.code_for(msg.supplier, channel)
    try:
        refusals.note(tenant_id=msg.tenant_id, supplier_id=msg.supplier.pk, number=dest, channel="sms",
                      code=msg.supplier_code, now=channel != "smpp")
    except Exception:
        logger.exception("Couldn't count a refused SMS")
    if msg.supplier.record_sent_back:
        return _route(msg, number, dest, body, channel, sent_back=True)
    return msg


def _undeliverable(msg):
    """Ours, but nowhere to send it: no client has it, or the client has no connection."""
    return msg.status == Message.NO_ROUTE or (msg.status == Message.FAILED and msg.client_code == "net:nobind")


def _route(msg, number, dest, body, channel="", sent_back=False):
    if number:
        msg.number = number
        msg.billing_group = number.billing_group
        msg.supplier = msg.supplier or number.billing_group.supplier
        msg.currency = number.billing_group.currency.code
        allocation = (Allocation.objects.filter(number=number, channel="sms", ends_at__isnull=True)
                      .select_related("client", "payment_terms").first())
        msg.rate_in, msg.rate_out, msg.payment_terms, card_currency = _rates_for(allocation, number)
        if card_currency:
            msg.currency = card_currency
        if number.billing_group.own_use:
            msg.rate_out = 0  # our own service: Money in from the Supplier, nobody to pay
        if number.billing_group.routing_type == "voice":
            allocation = None  # voice-only numbers don't route SMS
        if allocation and not number.blocked:
            msg.client = allocation.client
            # Deliver over HTTP if the client has an endpoint, then over a bind we make to their
            # server if they have one, otherwise over their SMPP bind to us.
            msg.http_endpoint = allocation.client.http_endpoints.filter(enabled=True).first()
            if not msg.http_endpoint:
                msg.client_smsc = allocation.client.client_smscs.filter(enabled=True).first()
            if not msg.http_endpoint and not msg.client_smsc:
                msg.client_bind = allocation.client.smpp_users.filter(enabled=True, role=SmppUser.CLIENT).first()

    rule = BlockRule.blocks(msg.source, dest, msg.client, msg.supplier, msg.billing_group, msg.received_at, body)
    msg.block_rule = rule
    if rule or (number and number.blocked):
        msg.status = Message.BLOCKED
        msg.last_error = f"Blocked by rule: {rule}" if rule else "Number is blocked"
        msg.rate_out = 0
    elif not msg.client:
        msg.status = Message.NO_ROUTE
        msg.last_error = "Number not found" if not number else "Number not allocated"
        msg.rate_out = 0
    elif not msg.http_endpoint and not msg.client_bind and not msg.client_smsc:
        msg.status = Message.FAILED
        msg.last_error = "Client has no enabled HTTP endpoint or SMPP bind"
        msg.client_code = "net:nobind"
    if (not sent_back and number and channel in ("smpp", "http") and msg.supplier
            and msg.supplier.send_back_undeliverable and _undeliverable(msg)):
        # The supplier asked us to send these back too, so they can deliver them another way.
        msg.rate_in = 0
        return _send_back(msg, channel, dest, body, number)
    if sent_back:
        # Refused: kept for the record only. Never forwarded later, never billed.
        if number:  # ours, but sent back because we couldn't deliver it
            msg.last_error = f"Sent back to the supplier: {msg.last_error}"[:300]
        msg.status, msg.rate_in, msg.rate_out = Message.NO_ROUTE, 0, 0
        msg.http_endpoint = msg.client_bind = msg.client_smsc = None
    msg.save()
    if number:
        number.billing_group.__class__.objects.filter(pk=number.billing_group_id).update(last_used=msg.received_at)
    return msg


def forward(msg: Message) -> bool:
    ep = msg.http_endpoint
    if not ep:
        return False
    params = {ep.to_param: msg.destination, ep.from_param: msg.source,
              ep.message_param: msg.body, ep.uuid_param: str(msg.uuid)}
    msg.forward_attempts += 1
    msg.last_attempt_at = timezone.now()
    from core.codes import from_exception
    from core.environment import customer_url_problem
    blocked = customer_url_problem(ep.url)  # #350: only public addresses on live; test-copy guard elsewhere
    try:
        if blocked:
            raise requests.RequestException(blocked)
        if ep.method == "GET":
            r = requests.get(ep.url, params=params, timeout=settings.FORWARD_TIMEOUT, allow_redirects=False)
        else:
            r = requests.post(ep.url, data=params, timeout=settings.FORWARD_TIMEOUT, allow_redirects=False)
        ok = 200 <= r.status_code < 300
        msg.last_error = "" if ok else f"HTTP {r.status_code}: {r.text[:200]}"
        msg.client_code = f"http:{r.status_code}"
    except requests.RequestException as e:
        ok = False
        msg.last_error = f"{type(e).__name__}: {e}"[:300]
        msg.client_code = "net:blocked" if blocked else from_exception(e)
    msg.status = Message.FORWARDED if ok else Message.FAILED
    if ok:
        msg.forwarded_at = timezone.now()
    elif msg.client_code == "http:429":
        # "Too many requests": not a failed delivery. Back in the queue without using up a try, so it goes
        # again on the next pass (seconds), not after the minutes-long back-off (lesson 16).
        msg.status, msg.forward_attempts = Message.RECEIVED, msg.forward_attempts - 1
        msg.last_error = "They asked us to slow down (HTTP 429); trying again in a moment."
    msg.save(update_fields=["status", "forward_attempts", "forwarded_at", "last_error", "last_attempt_at",
                            "client_code"])
    from . import parts
    parts.copy_result(msg.pk, {"status": msg.status, "forwarded_at": msg.forwarded_at, "last_error": msg.last_error,
                               "client_code": msg.client_code})
    return ok
