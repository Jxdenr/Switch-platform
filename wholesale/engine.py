"""Wholesale business rules in one place: accept or refuse, route, charge, and receipts.

The SMPP server, the HTTP API and the vendor router all call these functions.
"""
import re
import logging
import random
import time as _time
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Case, Count, F, Q, Sum, Value, When
from django.utils import timezone

from core.environment import customer_url_problem
from core.models import Country
from core.tenancy import use_tenant
from inventory.services import normalise
from core.codes import from_exception, smpp_key
from core.hotcache import cached
from sms.models import BlockRule
from . import pdu
from .models import BuyRate, Customer, Network, NetworkPrefix, OutboundMessage as M, Reply, RouteEntry, SellRate, \
    Vendor, VendorBind

logger = logging.getLogger("wholesale")

# SMPP command_status codes we answer customers with
ROK, RINVSRCADR, RINVDSTADR, RTHROTTLED, RSUBMITFAIL, RSYSERR = 0x00, 0x0A, 0x0B, 0x58, 0x45, 0x08
RX_NO_CREDIT = 0x45


# ---------- numbering ----------

NUMBERING_SECONDS = 300
MAX_PREFIXES_IN_MEMORY = 300000


def _numbering():
    """Every network prefix and country code, held in memory (reloaded every few minutes). None if the prefix
    table is too big to hold, and then each number is looked up in the database."""
    if NetworkPrefix.objects.count() > MAX_PREFIXES_IN_MEMORY:
        return None
    prefixes = {p.prefix: (p.network.country, p.network)
                for p in NetworkPrefix.objects.select_related("network__country")}
    codes = []
    for c in Country.objects.exclude(dial_code=""):
        for code in [c.dial_code, *EXTRA_PREFIXES.get(c.iso2, ())]:
            codes.append((code, c))
    return prefixes, codes


def lookup(number):
    """(country, network) for an international number, by longest matching prefix.
    Network is None when only the country is known. Ported numbers need an HLR/MNP lookup to be
    exact; prefix data gives the network the number was first issued to."""
    table = cached("numbering", None, _numbering, seconds=NUMBERING_SECONDS, shared=True)
    if table is None:
        return _lookup_db(number)
    prefixes, codes = table
    for i in range(min(len(number), 15), 0, -1):
        hit = prefixes.get(number[:i])
        if hit:
            return hit
    return _by_country_code(number, codes)


def _by_country_code(number, codes):
    hits = [(code, c) for code, c in codes if number.startswith(code)]
    if not hits:
        return None, None
    best = max(len(code) for code, _ in hits)
    countries = [c for code, c in hits if len(code) == best]
    return (countries[0] if len(countries) == 1 else _shared_code(countries)), None


def _lookup_db(number):
    prefixes = [number[:i] for i in range(min(len(number), 15), 0, -1)]
    hits = list(NetworkPrefix.objects.filter(prefix__in=prefixes).select_related("network__country"))
    if hits:
        hit = max(hits, key=lambda p: len(p.prefix))
        return hit.network.country, hit.network
    hits = []  # (prefix, country) for every code the number starts with
    for c in Country.objects.exclude(dial_code=""):
        for code in [c.dial_code, *EXTRA_PREFIXES.get(c.iso2, ())]:
            if number.startswith(code):
                hits.append((code, c))
    if not hits:
        return None, None
    best = max(len(code) for code, _ in hits)
    countries = [c for code, c in hits if len(code) == best]
    return (countries[0] if len(countries) == 1 else _shared_code(countries)), None


# Countries that own more than one prefix inside a shared code, so a number can be told apart from
# the main country without network data. Canada's area codes and the second +1 area codes come from
# Google's libphonenumber (v9.0.45, Dec 2026); add new overlay codes here when they open.
EXTRA_PREFIXES = {
    "CA": ["1" + ac for ac in (
        "204 226 236 249 250 257 263 273 289 306 343 354 365 367 368 382 403 416 418 428 431 437 438 450 "
        "468 474 506 514 519 548 579 581 584 587 600 604 613 622 633 639 647 672 683 705 709 742 753 778 "
        "780 782 807 819 825 867 873 879 902 905 942").split()],
    "DO": ["1829", "1849"],
    "JM": ["1658"],
    "PR": ["1939"],
    "KZ": ["76", "77"],
    "VA": ["3906698", "379"],
    "SJ": ["4779"],
    "AX": ["35818"],
    "CW": ["5999"],
    "BQ": ["5993", "5994", "5997"],
}


# Codes shared by a main country and smaller territories (e.g. +44 UK, Jersey, Guernsey).
# Without network prefix data, a number on a shared code is counted as the main country.
MAIN_COUNTRY_FOR_CODE = {"1": "US", "7": "RU", "39": "IT", "44": "GB", "47": "NO", "61": "AU", "212": "MA",
                         "262": "RE", "290": "SH", "358": "FI", "590": "GP", "599": "CW"}


def _shared_code(countries):
    """Pick the main country for a shared code, else the first by name."""
    main = MAIN_COUNTRY_FOR_CODE.get(countries[0].dial_code)
    return next((c for c in countries if c.iso2 == main), None) or sorted(countries, key=lambda c: c.name)[0]


def rate_for(model, account, country, network):
    rows = model.objects.filter(account=account, country=country)
    if network:
        r = rows.filter(network=network).first()
        if r:
            return r.rate
    r = rows.filter(network__isnull=True).first()
    return r.rate if r else None


# ---------- delivery-rate stats used by routing ----------

_stats_cache = {}


def clear_stats_cache():
    _stats_cache.clear()


def recent_delivery(vendor_ids, country, hours=24):
    """{vendor_id: (final messages, delivered %)} on one country, real (non-test) traffic only.

    A 24-hour figure doesn't change in a minute, so each answer is kept for ROUTING_STATS_SECONDS
    (default 60) in this process. Counting it afresh for every message took about 80 ms per message
    once a vendor had 300,000 messages to that country in the last day."""
    from core.tenancy import current
    ttl = settings.ROUTING_STATS_SECONDS
    key = (current(), getattr(country, "pk", country), tuple(sorted(vendor_ids)), hours)
    hit = _stats_cache.get(key)
    now = _time.monotonic()
    if ttl and hit and hit[0] > now:
        return hit[1]
    result = _count_delivery(vendor_ids, country, hours)
    if ttl:
        if len(_stats_cache) > 5000:
            _stats_cache.clear()
        _stats_cache[key] = (now + ttl, result)
    return result


def _count_delivery(vendor_ids, country, hours):
    since = timezone.now() - timedelta(hours=hours)
    rows = (M.objects.filter(vendor_id__in=vendor_ids, country=country, created_at__gte=since, test=False,
                             status__in=M.FINAL - {M.REJECTED})
            .values("vendor_id").annotate(n=Count("pk"), ok=Count("pk", filter=Q(status=M.DELIVERED))))
    return {r["vendor_id"]: (r["n"], 100.0 * r["ok"] / r["n"]) for r in rows}


@dataclass
class Candidate:
    vendor_id: int
    buy_rate: Decimal
    priority: int = 1
    delivery: float | None = None
    share: int | None = None


def candidates(customer: Customer, country, network, sell_rate, exclude=(), rng=random, rank=True):
    """Vendors that may carry this message, best first. rank=False: just which vendors could (used when
    accepting a message, where only "is there any route?" matters), without reading delivery stats."""
    plan = customer.route_plan
    # Numbers Clients are never a route for SMS to other numbers, even if a route row exists for them.
    vendors = {v.account_id for v in Vendor.objects.filter(enabled=True).exclude(account__client_kind="numbers")}
    with_binds = set(VendorBind.objects.filter(enabled=True).values_list("account_id", flat=True))
    allowed = (vendors & with_binds) - set(exclude)
    prio, shares = {}, {}
    if plan:
        entries = list(RouteEntry.objects.filter(plan=plan).filter(Q(country=country) | Q(country__isnull=True))
                       .filter(Q(network=network) | Q(network__isnull=True)))
        # most specific entries win: network > country > all countries
        for spec in ("network", "country", "any"):
            chosen = [e for e in entries if (spec == "network" and e.network_id) or
                      (spec == "country" and e.country_id and not e.network_id) or
                      (spec == "any" and not e.country_id)]
            if chosen:
                prio = {e.vendor_id: e.priority for e in chosen}
                shares = {e.vendor_id: e.share for e in chosen if e.share}
                break
        allowed &= set(prio)
    out = []
    for vid in allowed:
        buy = rate_for(BuyRate, vid, country, network)
        if buy is None:
            continue
        if not customer.allow_loss and buy >= sell_rate:
            continue
        out.append(Candidate(vid, buy, prio.get(vid, 1), share=shares.get(vid)))
    if not out or not rank:
        return out
    return rank_candidates(customer, out, country, rng)


def rank_candidates(customer, out, country, rng=random):
    """Put a message's possible vendors in the order to try them, by the customer's route plan mode."""
    plan = customer.route_plan
    stats = recent_delivery([c.vendor_id for c in out], country)
    for c in out:
        n, pct = stats.get(c.vendor_id, (0, None))
        c.delivery = pct if n >= 50 else None
    if plan and plan.min_delivery_pct:
        kept = [c for c in out if c.delivery is None or c.delivery >= plan.min_delivery_pct]
        out = kept or out  # never strand traffic only because every vendor is under the bar
    mode = plan.mode if plan else "lcr"
    if mode == "priority":
        out.sort(key=lambda c: (c.priority, c.buy_rate))
    elif mode == "quality":
        out.sort(key=lambda c: (-(c.delivery if c.delivery is not None else -1), c.buy_rate))
    elif mode == "split":
        out = weighted_order(out, rng)
    else:
        out.sort(key=lambda c: (c.buy_rate, c.priority))
    return out


def weighted_order(cands, rng=random):
    """Split mode: pick the first vendor at random by share (70/30 sends about 70% of messages to the
    first), then the rest by share, then vendors without a share cheapest first as failover."""
    cands = sorted(cands, key=lambda c: c.buy_rate)
    weighted = [c for c in cands if c.share]
    rest = [c for c in cands if not c.share]
    ordered = []
    while weighted:
        r = rng.random() * sum(c.share for c in weighted)
        for c in weighted:
            r -= c.share
            if r < 0:
                break
        weighted.remove(c)
        ordered.append(c)
    return ordered + rest


# ---------- accept or refuse ----------

@dataclass
class Result:
    status: int
    message: M | None
    reason: str = ""
    send_back: bool = False  # no price or no route on a one-bind Supplier: the caller sends it back (sms/streams.py)
    limit_key: str = ""  # replay the refusal notification after a multipart rollback


def _limit_hit(rule, destination, at):
    recent = M.objects.filter(destination=destination, created_at__gt=at - timedelta(hours=1)).exclude(
        status=M.REFUSED).count()
    return recent >= int(rule.value)


def check_rules(customer_account, source, destination, body, at):
    rules = cached("ws_rules", customer_account.pk, lambda: list(BlockRule.applying(customer=customer_account)))
    for r in rules:
        if r.matches(source, destination, body):
            return r
        if r.rule_type == BlockRule.LIMIT and r.value.isdigit() and _limit_hit(r, destination, at):
            return r
    return None


DEST_FORMAT = re.compile(r"\s*\+?[0-9 ().\-]*\s*")

def accept(account, fields, smpp_user=None, api_key=None, send_back=False):
    """Everything about one message happens inside the customer's own portal.

    send_back: the Supplier sends everything on one bind (crm.Account.sms_onward). A message we can't carry
    for want of a price or a route is then not stored here: the Result says send_back and the caller answers
    the Supplier's own send-back code and counts it, like any number that isn't ours (sms/streams.py)."""
    with use_tenant(account.tenant_id):
        return _accept(account, fields, smpp_user, api_key, send_back)


def _accept(account, fields, smpp_user=None, api_key=None, send_back=False):
    """Check a customer's message and either queue it (charging the customer) or refuse it.

    Refused messages are recorded too, with the reason, so customers' support questions can be
    answered. The SMPP status in the Result is what goes back in submit_sm_resp."""
    now = timezone.now()
    test_cfg = getattr(smpp_user, "wholesale", None) if smpp_user else api_key
    is_test = bool(test_cfg and test_cfg.test_mode)
    # Only ASCII digits and the usual formatting; anything else (a typed letter O, "tel:", ³) would
    # otherwise be dropped by normalise() and the SMS sent and charged to a different number (#375).
    dest_ok = bool(DEST_FORMAT.fullmatch(fields["destination"] or ""))
    dest = normalise(fields["destination"])
    expires_at = pdu.validity_deadline(fields.get("validity"), now) if not api_key else None
    msg = M(created_at=now, expires_at=expires_at, customer=account, smpp_user=smpp_user, api_key=api_key, test=is_test,
            source=fields["source"][:21], source_ton=fields.get("source_ton") or 0,
            source_npi=fields.get("source_npi") or 0, destination=dest[:21],
            esm_class=fields.get("esm_class", 0), data_coding=fields.get("data_coding", 0),
            # PostgreSQL can't store NUL in text: one such SMS used to fail with a database error (0x08)
            payload=fields.get("payload", b""), body=(fields.get("body") or "").replace("\0", ""),
            part_ref=fields.get("part_ref"), part_num=fields.get("part_num"), part_total=fields.get("part_total"),
            registered_delivery=fields.get("registered_delivery", 0))

    def refuse(code, reason, rule=None, route=False):
        if route and send_back:
            return Result(code, None, reason, send_back=True)
        msg.status, msg.reason, msg.block_rule = M.REFUSED, reason[:200], rule
        msg.answer_code = smpp_key(code)
        msg.save()
        return Result(code, msg, reason)

    customer = cached("ws_customer", account.pk, lambda: Customer.objects.filter(account=account).first())
    if not customer or not customer.enabled or not account.active:
        return refuse(RSUBMITFAIL, "Wholesale traffic is not enabled for this account", route=True)
    if not dest_ok or not (dest.isascii() and dest.isdigit()) or not 7 <= len(dest) <= 15:
        return refuse(RINVDSTADR, "Destination is not a valid international number", route=True)
    if not msg.source:
        return refuse(RINVSRCADR, "Sender ID is missing")
    if len(fields["source"]) > 20:
        return refuse(RINVSRCADR, "Sender ID exceeds the SMPP maximum of 20 characters")
    try:
        msg.source.encode("latin-1")  # submit_sm must carry the sender without replacement.
    except UnicodeEncodeError:
        # A lone JSON surrogate cannot be stored even in the refusal record.
        msg.source = msg.source.encode("utf-8", "replace").decode("utf-8")
        return refuse(RINVSRCADR, "Sender ID has characters SMPP can't carry")
    if not customer.sender_allowed(msg.source):
        return refuse(RINVSRCADR, f"Sender ID {msg.source} is not on this customer's allowed list")
    if customer.daily_limit and not is_test:
        sent_today = usage(account, now, month=False)[0]
        if sent_today >= customer.daily_limit:
            return _limit(refuse(RTHROTTLED, f"Daily cap of {customer.daily_limit} messages reached"), "daily_messages")
    if customer.monthly_limit and not is_test:
        sent_month = usage(account, now, month=True)[0]
        if sent_month >= customer.monthly_limit:
            return _limit(refuse(RTHROTTLED, f"Monthly cap of {customer.monthly_limit} messages reached"),
                          "monthly_messages")
    if customer.duplicate_minutes and msg.body:
        if M.objects.filter(customer=account, destination=dest, body=msg.body, part_num=msg.part_num,
                            created_at__gte=now - timedelta(minutes=customer.duplicate_minutes)).exclude(
                status=M.REFUSED).exists():
            return refuse(RSUBMITFAIL, f"Duplicate: same text to this number in the last "
                                       f"{customer.duplicate_minutes} min")
    rule = check_rules(account, msg.source, dest, msg.body, now)
    if rule:
        return refuse(RSUBMITFAIL, f"Blocked by rule: {rule}", rule)
    msg.country, msg.network = lookup(dest)
    if not msg.country:
        return refuse(RINVDSTADR, "Unknown country for this number", route=True)
    blocked = cached("ws_blocked", customer.pk, lambda: set(customer.blocked_countries.values_list("pk", flat=True)))
    if msg.country.pk in blocked:
        return refuse(RINVDSTADR, f"{msg.country} is a blocked destination for this customer", route=True)
    msg.charge_on = customer.charge_on

    if is_test:
        msg.sell_rate = test_cfg.test_price
    else:
        sell = cached("ws_sell", (account.pk, msg.country.pk, getattr(msg.network, "pk", None)),
                      lambda: rate_for(SellRate, account, msg.country, msg.network))
        if sell is None:
            return refuse(RINVDSTADR, f"No rate for {msg.network or msg.country} on this customer", route=True)
        msg.sell_rate = sell
        routes = cached("ws_routes", (customer.pk, customer.route_plan_id, customer.allow_loss, msg.country.pk,
                                      getattr(msg.network, "pk", None), sell),
                        lambda: bool(candidates(customer, msg.country, msg.network, sell, rank=False)))
        if not routes:
            return refuse(RSUBMITFAIL, f"No route to {msg.network or msg.country}", route=True)

    with transaction.atomic():
        c = Customer.objects.select_for_update().get(pk=customer.pk)
        price = msg.sell_rate
        if price and c.available is not None and c.available < price:
            return _limit(refuse(RX_NO_CREDIT, "Not enough credit"), "credit")
        if price and not is_test:
            cap = _spend_cap_hit(c, account, now, price)
            if cap:
                return _limit(refuse(RTHROTTLED, cap), cap.split()[0].lower() + "_spend")
        # Hold the price now so a burst can't run past the credit limit; refunded if it never goes out.
        if price:
            Customer.objects.filter(pk=c.pk).update(balance=F("balance") - price)
            if c.low_balance_alert is not None and c.balance >= c.low_balance_alert > c.balance - price:
                from crm.notify import notify
                transaction.on_commit(lambda: notify(account, "balance.low", key="low", once_per_day=True,
                                                     balance=str(c.balance - price),
                                                     warning_level=str(c.low_balance_alert)))
        msg.charged = price
        msg.status = M.QUEUED
        msg.answer_code = smpp_key(ROK)
        msg.next_attempt_at = now
        msg.save()
        if not is_test:
            count_usage(account.pk, now, messages=1, spend=price or Decimal(0))
    return Result(ROK, msg)


# ---------- running totals for the optional caps ----------

def _day(at):
    return timezone.localtime(at).date()


def count_usage(account_id, at, messages=0, spend=Decimal(0)):
    """Add to the customer's totals for the day `at` falls on (the message's own day, also for a later
    refund). Called inside the transaction that changes the charge."""
    from .models import CustomerUsage
    row, _ = CustomerUsage.objects.get_or_create(customer_id=account_id, day=_day(at))
    CustomerUsage.objects.filter(pk=row.pk).update(messages=F("messages") + messages, spend=F("spend") + spend)


def usage(account, now, month=False):
    """(messages, spend) for today, or for this month so far."""
    from .models import CustomerUsage
    qs = CustomerUsage.objects.filter(customer=account)
    qs = qs.filter(day__gte=_day(_month_start(now)), day__lte=_day(now)) if month else qs.filter(day=_day(now))
    t = qs.aggregate(n=Sum("messages"), s=Sum("spend"))
    return t["n"] or 0, t["s"] or Decimal(0)


# ---------- money ----------

def _limit(result, which):
    """Tell the customer's Notification URLs (if any) the first time a limit stops traffic each day."""
    from crm.notify import notify
    result.limit_key = which
    notify(result.message.customer, "limit.reached", key=which, once_per_day=True, limit=which, reason=result.reason)
    return result

def _month_start(now):
    return timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _spend_cap_hit(c, account, now, price):
    """The customer's optional daily / monthly spend caps, on what they are charged (live traffic)."""
    for cap, month, label in ((c.daily_spend_cap, False, "Daily"), (c.monthly_spend_cap, True, "Monthly")):
        if cap is None:
            continue
        spent = usage(account, now, month=month)[1]
        if spent + price > cap:
            return f"{label} spend cap of {cap} reached"
    return None

def refund(msg: M, why=""):
    if msg.charged:
        Customer.objects.filter(account_id=msg.customer_id).update(balance=F("balance") + msg.charged)
        if not msg.test:
            count_usage(msg.customer_id, msg.created_at, spend=-msg.charged)
        msg.charged = Decimal(0)


def settle(msg: M):
    """Apply the customer's billing basis once a message has its final status."""
    if msg.charge_on == Customer.DELIVERED and msg.status != M.DELIVERED:
        refund(msg)
    elif msg.charge_on == Customer.DELIVERED and msg.status == M.DELIVERED and not msg.charged:
        # e.g. a late real DELIVRD after we had marked it UNKNOWN and refunded
        Customer.objects.filter(account_id=msg.customer_id).update(balance=F("balance") - msg.sell_rate)
        if not msg.test:
            count_usage(msg.customer_id, msg.created_at, spend=msg.sell_rate)
        msg.charged = msg.sell_rate


# ---------- vendor results ----------

def vendor_accepted(msg_id, vendor_id, bind_id, vendor_message_id, buy_rate):
    raw = (vendor_message_id or "").strip().lower()
    M.objects.filter(pk=msg_id).update(
        status=M.SUBMITTED, vendor_id=vendor_id, vendor_bind_id=bind_id, vendor_message_id=raw[:65],
        vendor_code=smpp_key(ROK),
        vendor_message_id_alt=pdu.id_alternative(raw)[:65], buy_rate=buy_rate, submitted_at=timezone.now(),
        next_attempt_at=None)


def vendor_failed(msg_id, vendor_id, bind_id, error, retry_same=False, code=""):
    """The vendor refused it (or never answered). Try the next vendor, or reject it honestly.
    `code` is the vendor's answer as a status code key (smpp:0x.. or net:..), kept per attempt."""
    with transaction.atomic():
        msg = M.objects.select_for_update().get(pk=msg_id)
        msg.tried = msg.tried + [{"vendor": vendor_id, "bind": bind_id, "error": error[:120], "code": code,
                                  "at": timezone.now().isoformat(timespec="seconds"), "retry": retry_same}]
        msg.vendor_code = code or msg.vendor_code
        failures = [t for t in msg.tried if not t.get("retry")]
        if len(failures) >= settings.WHOLESALE_MAX_VENDOR_ATTEMPTS:
            return reject(msg, f"Rejected by {len(failures)} vendors, last: {error}")
        msg.next_attempt_at = timezone.now() + timedelta(seconds=1 if retry_same else 0)
        msg.save(update_fields=["tried", "next_attempt_at", "vendor_code"])


SILENT = ("net:noresp", "net:disconnect")


def vendor_silent(msg_id, vendor_id, bind_id, error, code, buy_rate):
    """The vendor never answered our submit_sm (timeout or the link dropped), so it may or may not have the
    message. The customer's "If a vendor doesn't answer" setting decides: try up to N more vendors, or stop
    here and give them an honest UNKNOWN receipt rather than risk the phone getting it twice."""
    with transaction.atomic():
        msg = M.objects.select_for_update().get(pk=msg_id)
        customer = Customer.objects.filter(account_id=msg.customer_id).first()
        silent_before = sum(1 for t in msg.tried if t.get("code") in SILENT)
        if not (customer and silent_before < customer.no_answer_retries):
            msg.tried = msg.tried + [{"vendor": vendor_id, "bind": bind_id, "error": error[:120], "code": code,
                                      "at": timezone.now().isoformat(timespec="seconds"), "retry": False}]
            msg.vendor_code = code
            msg.vendor_id, msg.vendor_bind_id, msg.buy_rate = vendor_id, bind_id, buy_rate
            msg.status, msg.stat, msg.err, msg.no_receipt = M.UNKNOWN, "UNKNOWN", "", True
            msg.reason = "The vendor didn't answer, so it may or may not have sent it. Not resent (customer setting)."
            msg.submitted_at = msg.done_at = timezone.now()
            msg.next_attempt_at = None
            settle(msg)
            _queue_dlr(msg)
            msg.save()
            return msg
    return vendor_failed(msg_id, vendor_id, bind_id, error, code=code)


def reject(msg: M, reason, stat="REJECTD"):
    """We accepted it but could not get it to any vendor. The receipt says exactly that."""
    msg.status = M.EXPIRED if stat == "EXPIRED" else M.REJECTED
    msg.reason, msg.stat, msg.err = reason[:200], stat, ""
    msg.done_at = timezone.now()
    msg.next_attempt_at = None
    refund(msg)
    _queue_dlr(msg)
    msg.save()


def tried_vendors(msg: M):
    return [t["vendor"] for t in msg.tried if not t.get("retry")]


# ---------- receipts from vendors ----------

STAT_TO_STATUS = {"DELIVRD": M.DELIVERED, "UNDELIV": M.UNDELIVERED, "EXPIRED": M.EXPIRED,
                  "DELETED": M.UNDELIVERED, "REJECTD": M.REJECTED, "UNKNOWN": M.UNKNOWN}


def find_by_vendor_id(vendor_id, dlr_id, lock=False):
    ids = pdu.id_candidates(dlr_id)
    since = timezone.now() - timedelta(days=7)
    qs = (M.objects.select_for_update() if lock else M.objects)
    qs = (qs.filter(vendor_id=vendor_id, created_at__gte=since)
          .filter(Q(vendor_message_id__in=ids) | Q(vendor_message_id_alt__in=ids)).order_by("-created_at"))
    # Many platforms count message ids from 1 again after a restart, so an id can match an old, finished
    # message too. A message still waiting for its receipt wins. An old finished one only counts as a repeat
    # receipt if it is recent; otherwise this receipt is for a message whose id we haven't saved yet (the
    # receipt beat the submit_sm_resp), so say "not found" and the caller retries for a while.
    waiting = qs.exclude(status__in=M.FINAL).first() or qs.filter(no_receipt=True).first()
    if waiting:
        return waiting
    done = qs.first()
    if done and done.created_at < timezone.now() - timedelta(minutes=REPEAT_RECEIPT_MINUTES):
        return None
    return done


REPEAT_RECEIPT_MINUTES = 30


def count_unmatched(bind_id, dlr_id):
    VendorBind.objects.filter(pk=bind_id).update(unmatched_dlrs=F("unmatched_dlrs") + 1)
    logger.warning("Receipt for unknown vendor id %s on vendor bind %s", dlr_id, bind_id)


def vendor_receipt(vendor_id, bind_id, receipt):
    """Store a vendor's receipt exactly as reported and queue it for the customer.
    Returns the message, or None if the ID matched nothing (the caller retries briefly, since a
    receipt can arrive before the vendor's submit_sm_resp has been saved).

    Status only moves forward: the first final receipt stands. Repeats and later contradicting
    receipts are kept in dlr_raw for support but change nothing. The one exception is our own
    "no receipt in time" UNKNOWN, which a late real receipt replaces."""
    with transaction.atomic():
        msg = find_by_vendor_id(vendor_id, receipt["id"], lock=True)
        if not msg:
            return None
        stat = receipt["stat"]
        msg.dlr_raw, msg.dlr_received_at = receipt["raw"], timezone.now()
        already_final = msg.status in M.FINAL and not msg.no_receipt
        if stat not in pdu.FINAL_STATS or already_final:  # intermediate (ENROUTE/ACCEPTD) or repeat
            msg.save(update_fields=["dlr_raw", "dlr_received_at"])
            return msg
        msg.stat, msg.err, msg.network_error = stat, receipt["err"], receipt["network_error"]
        msg.done_at = receipt["done_at"] or msg.dlr_received_at
        msg.status = STAT_TO_STATUS[stat]
        msg.no_receipt = False
        settle(msg)
        _queue_dlr(msg)
        msg.save(update_fields=RECEIPT_FIELDS)
        return msg


# What a receipt changes on a message (settle may change the charge, _queue_dlr the receipt to the customer).
RECEIPT_FIELDS = ["dlr_raw", "dlr_received_at", "stat", "err", "network_error", "done_at", "status", "no_receipt",
                  "charged", "dlr_state", "dlr_attempts", "dlr_error"]


def _expiry_candidates(query):
    # Bound each transaction to one candidate. Recheck the original status and
    # deadline under lock, skipping rows currently being updated by an answer.
    return query.values_list("pk", flat=True)[:1000]


def expire_unanswered(now=None):
    """Messages with a vendor and no receipt after the timeout: UNKNOWN, and we say why.
    A real receipt arriving later still replaces this."""
    now = now or timezone.now()
    cutoff = now - timedelta(hours=settings.WHOLESALE_DLR_TIMEOUT_HOURS)
    n = 0
    candidates = M.objects.filter(status=M.SUBMITTED, submitted_at__lt=cutoff)
    for pk in _expiry_candidates(candidates):
        with transaction.atomic():
            msg = candidates.select_for_update(skip_locked=True).filter(pk=pk).first()
            if msg is None:
                continue
            msg.status, msg.stat, msg.err, msg.no_receipt = M.UNKNOWN, "UNKNOWN", "", True
            msg.reason = f"No receipt from route within {settings.WHOLESALE_DLR_TIMEOUT_HOURS}h"
            msg.done_at = now
            settle(msg)
            _queue_dlr(msg)
            msg.save()
            n += 1
    # Content is personal data: keep the text only as long as needed, keep the metadata.
    keep = now - timedelta(days=settings.WHOLESALE_BODY_RETENTION_DAYS)
    M.objects.filter(created_at__lt=keep).exclude(body="").update(body="", payload=b"")
    Reply.objects.filter(received_at__lt=keep).exclude(body="").update(body="", payload=b"")
    qcut = now - timedelta(seconds=settings.WHOLESALE_QUEUE_TIMEOUT)
    candidates = M.objects.filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now),
                                  Q(created_at__lt=qcut) | Q(expires_at__lte=now),
                                  status=M.QUEUED, test=False)
    for pk in _expiry_candidates(candidates):
        with transaction.atomic():
            msg = candidates.select_for_update(skip_locked=True).filter(pk=pk).first()
            if msg is None:
                continue
            if msg.expires_at and msg.expires_at <= now:
                reject(msg, "SMPP validity period expired", stat="EXPIRED")
            else:
                reject(msg, "No vendor could take it in time", stat="UNDELIV")
            n += 1
    return n


# ---------- test binds ----------

def simulate_test(msg: M, rng=random):
    """Test bind: never sent anywhere. The receipt is simulated with the bind's delivered % and is
    marked test in our records and in the receipt's error field ("TST")."""
    cfg = msg.smpp_user.wholesale if msg.smpp_user_id else msg.api_key
    pct = cfg.test_delivered_pct if cfg else 100
    stat = "DELIVRD" if rng.random() * 100 < pct else "UNDELIV"
    msg.status, msg.stat, msg.err = STAT_TO_STATUS[stat], stat, "TST"
    msg.reason = "Test bind: simulated receipt, not sent to any network"
    msg.submitted_at = msg.done_at = timezone.now()
    msg.next_attempt_at = None
    settle(msg)
    _queue_dlr(msg)
    msg.save()


# ---------- receipts to customers ----------

def _queue_dlr(msg: M):
    msg.dlr_state = M.DLR_PENDING if msg.wants_dlr() else M.DLR_NONE
    msg.dlr_attempts = 0
    msg.dlr_error = ""


def due_dlrs(account_id, limit=50):
    """Receipts ready to go out to a customer over SMPP (picked by the SMPP server)."""
    now = timezone.now()
    qs = (M.objects.filter(customer_id=account_id, api_key__isnull=True,
                           dlr_attempts__lt=settings.WHOLESALE_DLR_MAX_ATTEMPTS)
          .filter(Q(dlr_state=M.DLR_PENDING) | Q(dlr_state=M.DLR_FAILED) |
                  Q(dlr_state=M.DLR_SENDING, dlr_last_attempt__lt=now - timedelta(seconds=60)))
          .filter(dlr_ready(now)).order_by("done_at"))
    # Claimed in one go: rows another SMPP process is claiming right now are skipped, not waited for, and
    # one UPDATE marks the whole batch as being sent (it was one UPDATE per receipt).
    with transaction.atomic():
        out = list(qs.select_for_update(skip_locked=True)[:limit])
        if out:
            M.objects.filter(pk__in=[m.pk for m in out]).update(
                dlr_state=M.DLR_SENDING, dlr_attempts=F("dlr_attempts") + 1, dlr_last_attempt=now)
    for m in out:
        m.dlr_state, m.dlr_attempts, m.dlr_last_attempt = M.DLR_SENDING, m.dlr_attempts + 1, now
    return out


def dlr_ready(now):
    """Receipts not failed, or failed and past their retry wait (30s * 2^attempts), in the query so receipts
    waiting to retry can't hide newer ones behind them."""
    from core.backoff import ready
    return ready(failed=Q(dlr_state=M.DLR_FAILED), attempts="dlr_attempts", last="dlr_last_attempt",
                 step=timedelta(seconds=30), max_attempts=settings.WHOLESALE_DLR_MAX_ATTEMPTS, now=now)


def claim_dlr(m, now):
    """Mark a receipt as being sent, only if nobody else did since we read it: several SMPP processes
    look for receipts for the same supplier when its binds are spread between them."""
    if not M.objects.filter(pk=m.pk, dlr_state=m.dlr_state, dlr_attempts=m.dlr_attempts).update(
            dlr_state=M.DLR_SENDING, dlr_attempts=m.dlr_attempts + 1, dlr_last_attempt=now):
        return False
    m.dlr_state, m.dlr_attempts, m.dlr_last_attempt = M.DLR_SENDING, m.dlr_attempts + 1, now
    return True


def release_dlrs(ids, error):
    """Release one session's outstanding claims in one conditional update."""
    return M.objects.filter(pk__in=ids, dlr_state=M.DLR_SENDING, dlr_attempts__gt=0).update(
        dlr_state=Case(When(dlr_attempts__gte=settings.WHOLESALE_DLR_MAX_ATTEMPTS,
                            then=Value(M.DLR_FAILED)), default=Value(M.DLR_PENDING)),
        dlr_last_attempt=None, dlr_error=error[:200], dlr_code="net:disconnect")


def dlr_result(msg_pk, ok, error="", code=""):
    if not ok and code == "net:disconnect":
        release_dlrs([msg_pk], error)
        return
    M.objects.filter(pk=msg_pk).update(dlr_state=M.DLR_SENT if ok else M.DLR_FAILED, dlr_error=error[:200],
                                       dlr_code=code)


def push_http_dlrs(limit=200):
    """POST receipts to customers' HTTP callback URLs. Called by the forward_pending worker."""
    import requests
    now = timezone.now()
    qs = (M.objects.filter(api_key__isnull=False, dlr_attempts__lt=settings.WHOLESALE_DLR_MAX_ATTEMPTS)
          .filter(Q(dlr_state=M.DLR_PENDING) | Q(dlr_state=M.DLR_FAILED)).filter(dlr_ready(now))
          .select_related("api_key"))
    from core.backoff import Round, deliver, fair, host_of
    qs = fair(qs, "api_key_id", "done_at", limit=limit)  # every customer gets a turn

    def send_one(m):
        data = {"id": m.message_id, "status": m.stat, "err": m.err, "network_error": m.network_error,
                "to": m.destination, "from": m.source,
                "done_at": m.done_at.isoformat() if m.done_at else "", "test": "1" if m.test else "0"}
        m.dlr_attempts += 1
        m.dlr_last_attempt = now
        blocked = customer_url_problem(m.api_key.dlr_url)  # #350
        try:
            if blocked:
                raise requests.RequestException(blocked)
            r = requests.post(m.api_key.dlr_url, data=data, timeout=settings.FORWARD_TIMEOUT, allow_redirects=False)
            ok, err = 200 <= r.status_code < 300, f"HTTP {r.status_code}"
            m.dlr_code = f"http:{r.status_code}"
        except requests.RequestException as e:
            ok, err = False, f"{type(e).__name__}: {e}"
            m.dlr_code = "net:blocked" if blocked else from_exception(e)
        m.dlr_state, m.dlr_error = (M.DLR_SENT, "") if ok else (M.DLR_FAILED, err[:200])
        m.save(update_fields=["dlr_state", "dlr_error", "dlr_attempts", "dlr_last_attempt", "dlr_code"])
        return m.dlr_code.startswith("net:")

    # A customer's server that is down or busy only holds up its own receipts; customers go side by side (#372).
    return deliver(qs, lambda m: host_of(m.api_key.dlr_url), send_one, Round())


# ---------- replies from handsets (two-way SMS) ----------

def match_reply(vendor_id, handset, to):
    """The customer's message this reply answers: the newest live message to this handset from the same
    sender ID or number, within WHOLESALE_REPLY_DAYS. If the vendor changed the address (some put their
    own long number in), fall back to the newest message this vendor carried to the handset."""
    since = timezone.now() - timedelta(days=settings.WHOLESALE_REPLY_DAYS)
    qs = M.objects.filter(destination=normalise(handset), created_at__gte=since, test=False,
                          vendor__isnull=False).order_by("-created_at")
    to_digits = normalise(to)
    same = Q(source__iexact=to.strip())
    if to_digits:
        same |= Q(source=to_digits) | Q(source="+" + to_digits) | Q(source="00" + to_digits)
    return (qs.filter(same).first()
            or qs.filter(vendor_id=vendor_id).first())


def vendor_reply(vendor_id, bind_id, fields):
    """Store a handset's reply and queue it for the customer it belongs to."""
    tenant_id = VendorBind.objects.values_list("tenant_id", flat=True).get(pk=bind_id, account_id=vendor_id)
    with use_tenant(tenant_id):
        return _store_vendor_reply(vendor_id, bind_id, fields)


def _store_vendor_reply(vendor_id, bind_id, fields):
    msg = match_reply(vendor_id, fields["source"], fields["destination"])
    r = Reply(received_at=timezone.now(), vendor_id=vendor_id, vendor_bind_id=bind_id, source=fields["source"],
              destination=fields["destination"], esm_class=fields["esm_class"], data_coding=fields["data_coding"],
              payload=fields["payload"], body=(fields["body"] or "").replace("\0", ""))
    if not msg:
        r.state, r.error = Reply.NO_MATCH, "No message to this handset in the last " \
                                           f"{settings.WHOLESALE_REPLY_DAYS} days"
    else:
        r.customer_id, r.original, r.api_key_id = msg.customer_id, msg, msg.api_key_id
        if msg.api_key_id and not (msg.api_key and msg.api_key.reply_url):
            r.state, r.error = Reply.NO_URL, "Their HTTP key has no Replies URL"
    r.save()
    return r


def _due(qs, now):
    qs = (qs.filter(attempts__lt=settings.WHOLESALE_DLR_MAX_ATTEMPTS)
          .filter(Q(state=Reply.PENDING) | Q(state=Reply.FAILED) |
                  Q(state=Reply.SENDING, last_attempt__lt=now - timedelta(seconds=60))))
    for r in qs.order_by("received_at"):
        if r.state == Reply.FAILED and (r.last_attempt or now) + timedelta(seconds=30 * 2 ** r.attempts) > now:
            continue
        yield r


def due_replies(account_id, limit=50):
    """Replies ready to go out to a customer over SMPP (picked by the SMPP server)."""
    now = timezone.now()
    out = []
    for r in _due(Reply.objects.filter(customer_id=account_id, api_key__isnull=True), now):
        if not Reply.objects.filter(pk=r.pk, state=r.state, attempts=r.attempts).update(
                state=Reply.SENDING, attempts=r.attempts + 1, last_attempt=now):
            continue  # another SMPP process took it
        r.state, r.attempts, r.last_attempt = Reply.SENDING, r.attempts + 1, now
        out.append(r)
        if len(out) >= limit:
            break
    return out


def reply_result(reply_pk, ok, error="", code=""):
    if not ok and code == "net:disconnect":
        Reply.objects.filter(pk=reply_pk, state=Reply.SENDING, attempts__gt=0).update(
            state=Case(When(attempts__gte=settings.WHOLESALE_DLR_MAX_ATTEMPTS,
                            then=Value(Reply.FAILED)), default=Value(Reply.PENDING)),
            last_attempt=None, error=error[:200], code=code)
        return
    Reply.objects.filter(pk=reply_pk).update(state=Reply.SENT if ok else Reply.FAILED, error=error[:200], code=code)


def push_http_replies(limit=200):
    """POST replies to customers' Replies URLs. Called by the forward_pending worker."""
    import requests
    now = timezone.now()
    qs = Reply.objects.filter(api_key__isnull=False).select_related("api_key", "original")
    from core.backoff import Round, deliver, host_of
    rnd = Round()
    # Take up to `limit` due replies, never more of one host than it may send in a pass (Round.per_partner),
    # so a busy host can't fill the pass and leave other customers' replies waiting.
    items, per_host = [], {}
    for r in _due(qs, now):
        if len(items) >= limit:
            break
        h = host_of(r.api_key.reply_url)
        if per_host.get(h, 0) >= rnd.per_partner:
            continue
        per_host[h] = per_host.get(h, 0) + 1
        items.append(r)

    def send_one(r):
        url = r.api_key.reply_url
        data = {"from": r.source, "to": r.destination, "text": r.body, "data_coding": r.data_coding,
                "received_at": r.received_at.isoformat(), "reply_to_id": r.original.message_id if r.original else ""}
        r.attempts, r.last_attempt = r.attempts + 1, now
        blocked = customer_url_problem(url) if url else ""  # #350
        try:
            if not url:
                raise requests.RequestException("Their HTTP key has no Replies URL")
            if blocked:
                raise requests.RequestException(blocked)
            resp = requests.post(url, data=data, timeout=settings.FORWARD_TIMEOUT, allow_redirects=False)
            ok, err = 200 <= resp.status_code < 300, f"HTTP {resp.status_code}"
            r.code = f"http:{resp.status_code}"
        except requests.RequestException as e:
            ok, err = False, f"{type(e).__name__}: {e}"
            r.code = "net:blocked" if blocked else from_exception(e)
        r.state, r.error = (Reply.SENT, "") if ok else (Reply.FAILED, err[:200])
        r.save(update_fields=["state", "error", "attempts", "last_attempt", "code"])
        return (r.code or "").startswith("net:")

    # Customers side by side, each customer's replies one at a time and in order (#372).
    return deliver(items, lambda r: host_of(r.api_key.reply_url), send_one, rnd)
