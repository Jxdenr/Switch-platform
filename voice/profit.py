"""Margins on calls: where voice makes and loses money, by route, by company and by product. Read-only.

Two products, never mixed (Jaden, 2026-12-17):
* "numbers": calls to our own numbers (DIDs), passed to the numbers/services Client they're allocated to.
* "routes": calls to any number that a Supplier sends us and we carry on to a route Client (voice/onward.py).

A route is Supplier -> country -> Client. Money in is what the Supplier pays us (Call.due_in), money out what we
pay the Client (Call.due_out). Calls that nobody pays for (sent back, never ours) are left out.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from crm.models import Account
from .models import Call

ZERO = Decimal(0)
PRODUCTS = {"numbers": "Calls to our numbers", "routes": "Calls carried on (routes)"}
# A busy route answering less than this is worth a mention (only with enough calls to judge).
LOW_ASR = 30.0
MIN_CALLS = 50


def _calls(start, end):
    """Calls that belong to a product, in [start, end)."""
    qs = Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end)
    return qs.filter(Q(billing_group__isnull=False) | Q(service="Carried on"))


def _product_q(product):
    return Q(billing_group__isnull=False) if product == "numbers" else Q(billing_group__isnull=True, service="Carried on")


SUMS = dict(calls=Count("pk"), answered=Count("pk", filter=Q(billsec__gt=0)), talk=Sum("billsec"),
            billable=Sum("billable_seconds"), revenue=Sum("due_in"), cost=Sum("due_out"))


def _agg(qs, *group):
    return qs.values(*group).annotate(**SUMS)


def _total(qs):
    return _finish(qs.aggregate(**SUMS))


def _finish(r):
    """Adds margin, margin %, minutes, ASR and ACD to an aggregate row."""
    rev, cost = r.get("revenue") or ZERO, r.get("cost") or ZERO
    r["revenue"], r["cost"], r["margin"] = rev, cost, rev - cost
    r["margin_pct"] = round(float(100 * (rev - cost) / rev), 1) if rev else None
    r["minutes"] = round(Decimal(r.get("billable") or 0) / 60, 1)
    r["asr"] = round(100 * r["answered"] / r["calls"], 1) if r["calls"] else None
    r["acd"] = round((r.get("talk") or 0) / r["answered"] / 60, 2) if r["answered"] else None
    r["per_minute"] = (r["margin"] / r["minutes"]).quantize(Decimal("0.00001")) if r["minutes"] else ZERO
    return r


def _names(ids):
    return {a.pk: str(a) for a in Account.objects.filter(pk__in={i for i in ids if i})}


def _country_names(ids):
    from core.models import Country
    return {c.pk: str(c) for c in Country.objects.filter(pk__in={i for i in ids if i})}


def main_currency(qs):
    """The currency most money came in, else the portal's default."""
    top = qs.exclude(currency="").values("currency").annotate(m=Sum("due_in"), n=Count("pk")).order_by("-m", "-n").first()
    if top:
        return top["currency"]
    from wholesale.models import wholesale_currency
    return wholesale_currency() or "GBP"


def summary(days=7, now=None, label=None, start=None, currency=None):
    """Voice margins for the `days` before `now` (or from `start` to `now`) in one currency (default: the one most
    money came in): totals, each product's routes, routes below cost, best routes, each company both ways and a
    few plain sentences. Calls in other currencies are named in other_currencies, never converted."""
    end = now or timezone.now()
    start = start or end - timedelta(days=days)
    qs = _calls(start, end)
    seen = set(qs.exclude(currency="").values_list("currency", flat=True).distinct())
    currency = currency if currency in seen else main_currency(qs)
    others = sorted(seen - {currency})
    qs = qs.filter(Q(currency=currency) | Q(currency=""))

    total = _total(qs)
    products = {}
    for key, title in PRODUCTS.items():
        p = _total(qs.filter(_product_q(key)))
        products[key] = {"key": key, "title": title, "total": p}

    rows = list(_agg(qs, "supplier_id", "country_id", "client_id", "billing_group_id"))
    names = _names([r["supplier_id"] for r in rows] + [r["client_id"] for r in rows])
    countries = _country_names([r["country_id"] for r in rows])
    routes = {}
    for r in rows:  # several billing groups to one country fold into one route
        product = "numbers" if r["billing_group_id"] else "routes"
        k = (product, r["supplier_id"], r["country_id"], r["client_id"])
        acc = routes.setdefault(k, {"product": product, "supplier_id": r["supplier_id"], "country_id": r["country_id"],
                                    "client_id": r["client_id"], "calls": 0, "answered": 0, "talk": 0,
                                    "billable": 0, "revenue": ZERO, "cost": ZERO})
        for f in ("calls", "answered", "talk", "billable"):
            acc[f] += r[f] or 0
        acc["revenue"] += r["revenue"] or ZERO
        acc["cost"] += r["cost"] or ZERO
    routes = [_finish(r) for r in routes.values()]
    for r in routes:
        r["supplier"] = names.get(r["supplier_id"], "?")
        r["client"] = names.get(r["client_id"], "No Client" if r["product"] == "numbers" else "Not carried")
        r["country"] = countries.get(r["country_id"], "Unknown country")
    for key in products:
        mine = sorted([r for r in routes if r["product"] == key], key=lambda r: -r["margin"])
        products[key]["routes"] = mine[:50]
        products[key]["route_count"] = len(mine)
    losing = sorted([r for r in routes if r["margin"] < 0], key=lambda r: r["margin"])
    top = sorted([r for r in routes if r["margin"] > 0], key=lambda r: -r["margin"])
    low_asr = sorted([r for r in routes if r["calls"] >= MIN_CALLS and r["asr"] is not None and r["asr"] < LOW_ASR],
                     key=lambda r: r["asr"])
    companies = both_ways(routes, names)
    return {"days": days, "start": start, "end": end, "currency": currency, "other_currencies": others,
            "total": total, "products": products, "losing": losing[:25],
            "losing_total": sum((r["margin"] for r in losing), ZERO), "top": top[:10], "low_asr": low_asr[:10],
            "companies": companies,
            "worth_a_look": worth_a_look(total, products, losing, low_asr, companies, days, label, currency, others)}


def both_ways(routes, names):
    """Each company's voice margin on calls they send us (as Supplier) and calls we send them (as Client)."""
    out = {}
    for r in routes:
        for pk, side in ((r["supplier_id"], "supplier"), (r["client_id"], "client")):
            if not pk:
                continue
            c = out.setdefault(pk, {"account_id": pk, "company": names.get(pk, "?"), "sent_us": 0,
                                    "margin_as_supplier": ZERO, "we_sent_them": 0, "margin_as_client": ZERO})
            if side == "supplier":
                c["sent_us"] += r["calls"]
                c["margin_as_supplier"] += r["margin"]
            else:
                c["we_sent_them"] += r["calls"]
                c["margin_as_client"] += r["margin"]
    for c in out.values():
        c["both"] = bool(c["sent_us"] and c["we_sent_them"])
        c["total"] = c["margin_as_supplier"] + c["margin_as_client"]
    return sorted(out.values(), key=lambda c: c["total"])


def _period(days, label):
    return f"in {label}" if label else f"in the last {days:g} days"


def worth_a_look(total, products, losing, low_asr, companies, days, label, currency, others):
    """A few plain sentences, for the page and the AI's answer. Neutral words: a route below cost is often a choice."""
    if not total["calls"]:
        return [f"No calls {_period(days, label)}, so there's nothing to judge yet."]
    notes = [f"Voice made {total['margin']:.2f} {currency} on {total['minutes']:,} billed minutes "
             f"{_period(days, label)}" + (f" ({total['margin_pct']}% of money in)." if total["margin_pct"] is not None else ".")]
    parts = [f"{p['title'].lower()} {p['total']['margin']:.2f}" for p in products.values() if p["total"]["calls"]]
    if len(parts) > 1:
        notes.append("By product: " + ", ".join(parts) + ".")
    if losing:
        w = losing[0]
        notes.append(f"{len(losing)} route{'s' if len(losing) != 1 else ''} ran below cost, "
                     f"{-sum((r['margin'] for r in losing), ZERO):.2f} in total. The largest: {w['supplier']} to "
                     f"{w['country']} through {w['client']} ({w['margin']:.2f} on {w['minutes']:,} minutes).")
    if low_asr:
        r = low_asr[0]
        notes.append(f"Lowest answer rate on a busy route: {r['supplier']} to {r['country']} through {r['client']}, "
                     f"{r['asr']}% of {r['calls']:,} calls answered.")
    for co in companies:
        if co["total"] < 0:
            notes.append(f"{co['company']} is {-co['total']:.2f} below cost on voice overall.")
            break
    if others:
        notes.append(f"Figures are in {currency}; calls billed in {', '.join(others)} are shown separately "
                     f"(pick the currency), never converted.")
    return notes[:6]
