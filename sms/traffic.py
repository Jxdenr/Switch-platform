"""Supplier traffic: everything a Supplier sends us, in one view, with a filter for each stream. Read-only.

A Supplier sends everything on one bind (sms/streams.py); each SMS or call lands in one stream, by the number:

* "ours"      Our numbers: numbers we hold. The Supplier pays us their revenue share (Money in); the numbers
              Client gets Money out, except on "Own use" blocks, which are our own services (no Money out).
              Every one is a full record (sms.Message, voice.Call with a billing group).
* "wholesale" Any other number. Carried on to a Client (wholesale.OutboundMessage, voice.Call "Carried on"),
              or sent back with the Supplier's code. Sent-backs are only counted per day, country and code
              (sms.SentBack), never stored one by one, which is what keeps the record count down.

Money is never converted: each row keeps its own currency.
"""
from collections import defaultdict
from datetime import timezone as dt_tz
from decimal import Decimal

from django.db.models import Count, Q, Sum

ZERO = Decimal(0)
ALL, OURS, OWN, WHOLESALE, CARRIED, SENT_BACK = "all", "ours", "own", "wholesale", "carried", "sent_back"
# The Stream filter. Wholesale includes what we sent back: it is still that Supplier's wholesale traffic.
STREAMS = [
    (ALL, "All traffic", "Everything this Supplier sent us: our numbers and wholesale."),
    (OURS, "Our numbers", "Only traffic to numbers we hold (revenue share), including Own use blocks."),
    (OWN, "Our numbers: own use", "Only traffic to number blocks marked Own use: our own services."),
    (WHOLESALE, "Wholesale", "Only traffic to numbers that aren't ours: carried on to a Client, or sent back."),
    (CARRIED, "Wholesale: carried on", "Only wholesale traffic we passed to a Client."),
    (SENT_BACK, "Wholesale: sent back", "Only wholesale traffic we refused with the Supplier's send-back code."),
]
# SMS and calls are never shown together: one or the other (Jaden, 2026-12-21).
CHANNELS = [("sms", "SMS"), ("voice", "Calls")]
# Which row kinds each Stream choice shows.
SHOWS = {ALL: {OURS, OWN, CARRIED, SENT_BACK}, OURS: {OURS, OWN}, OWN: {OWN},
         WHOLESALE: {CARRIED, SENT_BACK}, CARRIED: {CARRIED}, SENT_BACK: {SENT_BACK}}
LABELS = {OURS: "Our numbers", OWN: "Our numbers: own use", CARRIED: "Wholesale: carried on",
          SENT_BACK: "Wholesale: sent back"}


def _row(kind, channel, supplier_id, country, currency="", count=0, minutes=None, money_in=None, money_out=None):
    money_in, money_out = money_in or ZERO, money_out or ZERO
    return {"kind": kind, "stream": LABELS[kind], "wholesale": kind in (CARRIED, SENT_BACK), "channel": channel,
            "channel_label": "SMS" if channel == "sms" else "Calls", "supplier_id": supplier_id,
            "country": country or "Unknown country", "currency": currency, "count": count or 0, "minutes": minutes,
            "money_in": money_in, "money_out": money_out, "margin": money_in - money_out}


def _sms_ours(start, end, supplier_id):
    from .models import Message
    qs = Message.objects.filter(received_at__gte=start, received_at__lt=end, number__isnull=False)
    qs = qs.exclude(Message.outcome_q(Message.REJECTED))  # sent back or blocked: no money, not "landed"
    if supplier_id:
        qs = qs.filter(supplier_id=supplier_id)
    for r in qs.values("supplier_id", "billing_group__country__name", "billing_group__own_use", "currency").annotate(
            n=Count("pk"), i=Sum("rate_in"), o=Sum("rate_out")):
        yield _row(OWN if r["billing_group__own_use"] else OURS, "sms", r["supplier_id"],
                   r["billing_group__country__name"], r["currency"], r["n"], None, r["i"], r["o"])


def _sms_carried(start, end, supplier_id):
    from wholesale.models import OutboundMessage as M, wholesale_currency
    qs = M.objects.filter(created_at__gte=start, created_at__lt=end, test=False).exclude(status=M.REFUSED)
    if supplier_id:
        qs = qs.filter(customer_id=supplier_id)
    currency = wholesale_currency()
    for r in qs.values("customer_id", "country__name").annotate(
            n=Count("pk"), i=Sum("charged"), o=Sum("buy_rate", filter=Q(vendor__isnull=False))):
        yield _row(CARRIED, "sms", r["customer_id"], r["country__name"], currency, r["n"], None, r["i"], r["o"])


def _calls(start, end, supplier_id, kind):
    from voice.models import Call
    qs = Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end)
    qs = qs.filter(billing_group__isnull=False) if kind == OURS else qs.filter(billing_group__isnull=True,
                                                                                service="Carried on")
    if supplier_id:
        qs = qs.filter(supplier_id=supplier_id)
    for r in qs.values("supplier_id", "country__name", "billing_group__own_use", "currency").annotate(
            n=Count("pk"), secs=Sum("billable_seconds"), i=Sum("due_in"), o=Sum("due_out")):
        k = CARRIED if kind == CARRIED else (OWN if r["billing_group__own_use"] else OURS)
        yield _row(k, "voice", r["supplier_id"], r["country__name"], r["currency"], r["n"],
                   round(Decimal(r["secs"] or 0) / 60, 1), r["i"], r["o"])


def _sent_back(start, end, supplier_id, channel):
    from core.models import Country
    from .models import SentBack
    from .refusals import flush
    flush()  # include this process's last few seconds
    qs = SentBack.objects.filter(channel=channel, day__gte=start.astimezone(dt_tz.utc).date(),
                                 day__lte=end.astimezone(dt_tz.utc).date())
    if supplier_id:
        qs = qs.filter(supplier_id=supplier_id)
    names = dict(Country.objects.exclude(iso2="").values_list("iso2", "name"))
    for r in qs.values("supplier_id", "country").annotate(n=Sum("count")):
        yield _row(SENT_BACK, channel, r["supplier_id"], names.get(r["country"]), "", r["n"])


def summary(start, end, supplier_id=None, stream=ALL, channel="all"):
    """Rows (one per Supplier, stream, way and country) and totals per stream, for [start, end)."""
    from crm.models import Account
    show = SHOWS.get(stream, SHOWS[ALL])
    ways = ["sms", "voice"] if channel not in ("sms", "voice") else [channel]
    rows = []
    for way in ways:
        if show & {OURS, OWN}:
            rows += [r for r in (_sms_ours(start, end, supplier_id) if way == "sms"
                                 else _calls(start, end, supplier_id, OURS)) if r["kind"] in show]
        if CARRIED in show:
            rows += list(_sms_carried(start, end, supplier_id) if way == "sms"
                         else _calls(start, end, supplier_id, CARRIED))
        if SENT_BACK in show:
            rows += list(_sent_back(start, end, supplier_id, way))
    names = dict(Account.objects.filter(pk__in={r["supplier_id"] for r in rows}).values_list("pk", "title"))
    for r in rows:
        r["supplier"] = names.get(r["supplier_id"], "Unknown Supplier")
    order = {OURS: 0, OWN: 1, CARRIED: 2, SENT_BACK: 3}
    rows.sort(key=lambda r: (r["supplier"], order[r["kind"]], r["channel"], -r["count"], r["country"]))

    totals = {}
    for kind in (OURS, OWN, CARRIED, SENT_BACK):
        if kind not in show:
            continue
        mine = [r for r in rows if r["kind"] == kind]
        money = defaultdict(lambda: {"money_in": ZERO, "money_out": ZERO, "margin": ZERO})
        for r in mine:
            if r["currency"]:
                m = money[r["currency"]]
                m["money_in"] += r["money_in"]
                m["money_out"] += r["money_out"]
                m["margin"] += r["money_in"] - r["money_out"]
        totals[kind] = {"label": LABELS[kind], "kind": kind,
                        "sms": sum(r["count"] for r in mine if r["channel"] == "sms"),
                        "calls": sum(r["count"] for r in mine if r["channel"] == "voice"),
                        "money": dict(money)}
    return {"rows": rows, "totals": totals}
