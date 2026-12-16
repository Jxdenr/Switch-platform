"""Traffic and money per portal, for the platform admin's master pages.

Three kinds of traffic carry money on the switch:

* Inbound SMS to numbers (sms.Message): the supplier pays the portal ``rate_in``, the portal pays
  its client ``rate_out``. Unrouted and blocked SMS are left out, as on the portal's own dashboard.
* Voice calls (voice.Call) passed to a client: ``due_in`` from the supplier, ``due_out`` to the client.
* Outbound (wholesale) SMS (wholesale.OutboundMessage): the customer is charged ``charged`` and the
  vendor costs ``buy_rate``. Test traffic and messages we refused are left out.

"Revenue" here is what each portal's own customers are charged: the portal's business, not the
platform's income. Portals don't pay the platform a fee yet, so there is nothing else to count.

Only counts and money: never message text or phone numbers. Every query is one aggregate over a
date range (each table has an index on its date), grouped by portal and currency, and the cross-portal
result is cached for a couple of minutes so sorting and reloading don't re-read the record tables.
The SMPP server and router use their own database connections, and these reads never lock their writes.
"""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate, TruncHour
from django.utils import timezone

from . import tenancy
from .dashboard import PERIODS, ZERO, chart, period_bounds

CACHE_SECONDS = 120
SERVICES = [("sms_in", "Inbound SMS (numbers)"), ("sms_out", "Outbound SMS (wholesale)"), ("voice", "Voice calls")]

SORTS = {"name": "Portal", "sms_in": "SMS in", "sms_out": "SMS out", "minutes": "Voice minutes",
         "revenue": "Money in", "cost": "Money out", "margin": "Margin", "margin_pct": "Margin %"}


def _empty():
    return {"sms_in": 0, "sms_out": 0, "calls": 0, "minutes": ZERO, "money": {}}


def _add(row, cur, rev, cost):
    m = row["money"].setdefault(cur or settings.DEFAULT_CURRENCY, [ZERO, ZERO])
    m[0] += rev or ZERO
    m[1] += cost or ZERO


def _querysets(start, end):
    from sms.models import Message
    from voice.models import Call
    from wholesale.models import OutboundMessage as Out
    sms = Message.objects.filter(received_at__gte=start, received_at__lt=end).exclude(
        status__in=[Message.NO_ROUTE, Message.BLOCKED])
    calls = Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end, client__isnull=False)
    out = Out.objects.filter(created_at__gte=start, created_at__lt=end, test=False).exclude(status=Out.REFUSED)
    return sms, calls, out


def _collect(start, end, group=("tenant_id",)):
    """{key: row} where key is the value(s) of `group`. Runs three aggregate queries."""
    from wholesale.models import wholesale_currency
    sms, calls, out = _querysets(start, end)
    rows = {}

    def row(r):
        k = tuple(r[g] for g in group)
        return rows.setdefault(k[0] if len(k) == 1 else k, _empty())

    for r in sms.values(*group, "currency").annotate(n=Count("pk"), i=Sum("rate_in"), o=Sum("rate_out")):
        x = row(r)
        x["sms_in"] += r["n"]
        _add(x, r["currency"], r["i"], r["o"])
    for r in calls.values(*group, "currency").annotate(n=Count("pk"), s=Sum("billable_seconds"), i=Sum("due_in"),
                                                       o=Sum("due_out")):
        x = row(r)
        x["calls"] += r["n"]
        x["minutes"] += Decimal(r["s"] or 0) / 60
        _add(x, r["currency"], r["i"], r["o"])
    for r in out.values(*group).annotate(n=Count("pk"), i=Sum("charged"),
                                         o=Sum("buy_rate", filter=Q(vendor__isnull=False))):
        x = row(r)
        x["sms_out"] += r["n"]
        _add(x, wholesale_currency(r.get("tenant_id")), r["i"], r["o"])  # each portal's own currency
    return rows


def _money_list(money, symbols):
    """[{cur, sym, revenue, cost, margin, margin_pct}] biggest revenue first. Currencies are never added."""
    out = []
    for cur, (rev, cost) in money.items():
        margin = rev - cost
        out.append({"cur": cur, "sym": symbols.get(cur, ""), "revenue": rev, "cost": cost, "margin": margin,
                    "margin_pct": (margin / rev * 100) if rev else None})
    out.sort(key=lambda m: m["revenue"], reverse=True)
    return out


def _symbols():
    from .models import Currency
    return {c.code: c.symbol for c in Currency.objects.all()}


def _as_period(period):
    """A core.periods.Period, from one or from a quick-choice key ("7d")."""
    from django.http import QueryDict
    from .periods import Period, resolve
    if isinstance(period, Period):
        return period
    return resolve(QueryDict(f"period={period}"), PERIODS, "7d", period_bounds)


def portal_traffic(period):
    """Every portal's traffic and money for a period (a quick-choice key or a core.periods.Period; cached
    briefly). Returns {"rows": [...], "totals": {...}, "start", "end", "as_of"}."""
    from .models import Tenant
    per = _as_period(period)
    key = f"platform_stats:{per.cache_key()}:{timezone.localdate().isoformat()}"
    data = cache.get(key)
    if data is None:
        start, end = per.start, per.end
        with tenancy.all_tenants():
            data = {"by_portal": _collect(start, end), "start": start, "end": end, "as_of": timezone.now()}
        cache.set(key, data, CACHE_SECONDS)
    sym = _symbols()
    rows, totals = [], _empty()
    for t in Tenant.objects.order_by("name"):
        x = data["by_portal"].get(t.pk) or _empty()
        money = _money_list(x["money"], sym)
        rows.append({"t": t, "sms_in": x["sms_in"], "sms_out": x["sms_out"], "calls": x["calls"],
                     "minutes": x["minutes"], "money": money, "main": money[0] if money else None})
        for k in ("sms_in", "sms_out", "calls", "minutes"):
            totals[k] += x[k]
        for cur, (rev, cost) in x["money"].items():
            _add(totals, cur, rev, cost)
    totals["money"] = _money_list(totals["money"], sym)
    return {"rows": rows, "totals": totals, "start": data["start"], "end": data["end"], "as_of": data["as_of"]}


def sort_rows(rows, sort):
    """Sort by a column; '-' in front for biggest first. Money columns sort by each portal's main currency
    (the one it earns most in), since amounts in different currencies can't be compared."""
    desc = sort.startswith("-")
    col = sort.lstrip("-")
    if col not in SORTS:
        col, desc = "revenue", True
    if col == "name":
        key = lambda r: r["t"].name.lower()  # noqa: E731
    elif col in ("revenue", "cost", "margin", "margin_pct"):
        key = lambda r: (r["main"] is not None, (r["main"] or {}).get(col) or ZERO)  # noqa: E731
    else:
        key = lambda r: r[col]  # noqa: E731
    return sorted(rows, key=key, reverse=desc), ("-" if desc else "") + col


# --- One portal ---------------------------------------------------------------------------------

def portal_detail(tenant, period):
    """Traffic, money, a chart and top customers for one portal. Counts and money only."""
    per = _as_period(period)
    start, end, (pstart, pend) = per.start, per.end, per.prev
    sym = _symbols()
    with tenancy.use_tenant(tenant):
        now_rows = _collect(start, end, group=("tenant_id",)).get(tenant.pk) or _empty()
        prev_rows = _collect(pstart, pend, group=("tenant_id",)).get(tenant.pk) or _empty()
        money = _money_list(now_rows["money"], sym)
        main = money[0]["cur"] if money else tenant.default_currency
        prev_money = {m["cur"]: m for m in _money_list(prev_rows["money"], sym)}
        services = _by_service(start, end, sym)
        top = _top_customers(start, end, main)
        points = _series(start, end, per.hourly, main)
    head = money[0] if money else {"cur": main, "sym": sym.get(main, ""), "revenue": ZERO, "cost": ZERO,
                                   "margin": ZERO, "margin_pct": None}
    prev = prev_money.get(main)
    return {"start": start, "end": end, "money": money, "head": head, "others": money[1:],
            "traffic": now_rows, "prev_traffic": prev_rows,
            "delta": {"revenue": _change(head["revenue"], prev["revenue"] if prev else ZERO),
                      "margin": _change(head["margin"], prev["margin"] if prev else ZERO),
                      "sms_in": _change(now_rows["sms_in"], prev_rows["sms_in"]),
                      "sms_out": _change(now_rows["sms_out"], prev_rows["sms_out"])},
            "services": services, "top": top, "chart": chart(points), "main": main, "sym": sym.get(main, "")}


def _change(now, before):
    if not before:
        return None
    return float((Decimal(now) - Decimal(before)) / Decimal(before) * 100)


def _by_service(start, end, sym):
    """One line per service (and currency): volume, revenue, cost, margin, and how well it got through."""
    from sms.models import Message
    from wholesale.models import OutboundMessage as Out, wholesale_currency
    sms, calls, out = _querysets(start, end)
    lines = []
    for r in sms.values("currency").annotate(n=Count("pk"), ok=Count("pk", filter=Q(status=Message.FORWARDED)),
                                             i=Sum("rate_in"), o=Sum("rate_out")):
        lines.append(("sms_in", r["currency"], f"{r['n']:,} SMS", r["i"], r["o"],
                      _pct(r["ok"], r["n"]), "passed to clients"))
    r = out.aggregate(n=Count("pk"), final=Count("pk", filter=Q(status__in=Out.FINAL)),
                      ok=Count("pk", filter=Q(status=Out.DELIVERED)), i=Sum("charged"),
                      o=Sum("buy_rate", filter=Q(vendor__isnull=False)))
    if r["n"]:
        lines.append(("sms_out", wholesale_currency(), f"{r['n']:,} SMS", r["i"], r["o"],
                      _pct(r["ok"], r["final"]), "delivered"))
    for r in calls.values("currency").annotate(n=Count("pk"), s=Sum("billable_seconds"),
                                               ans=Count("pk", filter=Q(answer_stamp__isnull=False)),
                                               i=Sum("due_in"), o=Sum("due_out")):
        mins = Decimal(r["s"] or 0) / 60
        lines.append(("voice", r["currency"], f"{r['n']:,} calls · {mins:,.0f} min", r["i"], r["o"],
                      _pct(r["ans"], r["n"]), "answered"))
    labels = dict(SERVICES)
    out_lines = []
    for key, cur, volume, rev, cost, pct, pct_label in lines:
        rev, cost = rev or ZERO, cost or ZERO
        cur = cur or settings.DEFAULT_CURRENCY
        out_lines.append({"key": key, "label": labels[key], "cur": cur, "sym": sym.get(cur, ""), "volume": volume,
                          "revenue": rev, "cost": cost, "margin": rev - cost, "pct": pct, "pct_label": pct_label})
    return out_lines


def _pct(part, whole):
    return round(part / whole * 100, 1) if whole else None


def _series(start, end, hourly, currency):
    """[(bucket, revenue, cost)] in one currency, all three services added, empty buckets filled."""
    from wholesale.models import wholesale_currency
    sms, calls, out = _querysets(start, end)
    acc = {}

    def add(qs, field, rev, cost):
        trunc = TruncHour(field) if hourly else TruncDate(field)
        for r in qs.annotate(b=trunc).values("b").annotate(i=Sum(rev), o=Sum(cost)):
            k = _key(r["b"], hourly)
            x = acc.setdefault(k, [ZERO, ZERO])
            x[0] += r["i"] or ZERO
            x[1] += r["o"] or ZERO

    add(sms.filter(currency=currency), "received_at", "rate_in", "rate_out")
    add(calls.filter(currency=currency), "start_stamp", "due_in", "due_out")
    if wholesale_currency() == currency:
        from django.db.models import Case, DecimalField, When
        add(out, "created_at", "charged",
            Case(When(vendor__isnull=False, then="buy_rate"), default=ZERO, output_field=DecimalField()))
    points, cur = [], timezone.localtime(start)
    if not hourly:
        cur = cur.replace(hour=0, minute=0, second=0, microsecond=0)
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    while cur < end:
        k = _key(cur, hourly)
        i, o = acc.get(k, [ZERO, ZERO])
        points.append((k, i, o))
        cur += step
    return points


def _key(v, hourly):
    from datetime import datetime
    if isinstance(v, datetime):
        v = timezone.localtime(v) if timezone.is_aware(v) else v
        return v.replace(minute=0, second=0, microsecond=0, tzinfo=None) if hourly else v.date()
    return v


def _top_customers(start, end, currency, limit=8):
    """The portal's customers who brought it the most revenue, in its main currency: suppliers sending
    SMS or calls to its numbers, and outbound SMS customers. Names, volumes and money only."""
    from wholesale.models import wholesale_currency
    sms, calls, out = _querysets(start, end)
    acc = {}

    def row(pk, title, kind):
        return acc.setdefault((pk, kind), {"id": pk, "title": title, "kind": kind, "volume": 0, "unit": "",
                                           "revenue": ZERO, "cost": ZERO})

    for r in (sms.filter(currency=currency, supplier__isnull=False).values("supplier_id", "supplier__title")
              .annotate(n=Count("pk"), i=Sum("rate_in"), o=Sum("rate_out"))):
        x = row(r["supplier_id"], r["supplier__title"], "Sends SMS to its numbers")
        x["volume"] += r["n"]
        x["unit"] = "SMS"
        x["revenue"] += r["i"] or ZERO
        x["cost"] += r["o"] or ZERO
    for r in (calls.filter(currency=currency, supplier__isnull=False).values("supplier_id", "supplier__title")
              .annotate(s=Sum("billable_seconds"), i=Sum("due_in"), o=Sum("due_out"))):
        x = row(r["supplier_id"], r["supplier__title"], "Sends calls to its numbers")
        x["volume"] += int((r["s"] or 0) / 60)
        x["unit"] = "min"
        x["revenue"] += r["i"] or ZERO
        x["cost"] += r["o"] or ZERO
    if wholesale_currency() == currency:
        for r in (out.values("customer_id", "customer__title")
                  .annotate(n=Count("pk"), i=Sum("charged"), o=Sum("buy_rate", filter=Q(vendor__isnull=False)))):
            x = row(r["customer_id"], r["customer__title"], "Sends outbound SMS")
            x["volume"] += r["n"]
            x["unit"] = "SMS"
            x["revenue"] += r["i"] or ZERO
            x["cost"] += r["o"] or ZERO
    rows = sorted(acc.values(), key=lambda x: x["revenue"], reverse=True)[:limit]
    for x in rows:
        x["margin"] = x["revenue"] - x["cost"]
    return rows


def billing(tenant, limit=10):
    """The portal's latest invoices and statements (and how many failed to email), plus its outbound
    customers' balances."""
    from crm.models import Document
    from wholesale.models import Customer
    with tenancy.use_tenant(tenant):
        docs = list(Document.objects.select_related("account").order_by("-created_at")[:limit])
        bal = Customer.objects.aggregate(n=Count("pk"), owing=Count("pk", filter=Q(balance__lt=0)),
                                         owed=Sum("balance", filter=Q(balance__lt=0)),
                                         credit=Sum("balance", filter=Q(balance__gt=0)))
        failed = Document.objects.filter(sent_at__isnull=True).exclude(last_error="").count()
    bal["owed"] = -(bal["owed"] or ZERO)
    bal["credit"] = bal["credit"] or ZERO
    return {"documents": docs, "balances": bal, "failed": failed}
