"""Profit on outbound SMS: where we make money, where we lose it, and what a route change would do.

Read-only. Nothing here changes routing or rates: the Profit page and the AI help both call these
functions to show figures and suggestions, and a person makes any change on the Route plans page.

Words used (Jaden's rule): the supplier sends us the traffic and pays us (OutboundMessage.customer),
the client carries it for us and we pay them (OutboundMessage.vendor).
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from crm.models import Account
from .engine import _count_delivery, candidates, rate_for
from .models import BuyRate, Customer, OutboundMessage as M, SellRate, Vendor, VendorBind

ZERO = Decimal(0)
DAYS_IN_MONTH = 30
# A supplier/country with fewer messages than this in the period isn't worth a suggestion.
MIN_VOLUME = 50
# Ignore a cheaper client whose delivered % is this many points below the client used now.
QUALITY_SLACK = 5.0


def _since(days, now=None):
    return (now or timezone.now()) - timedelta(days=days)


def _live(days, now=None):
    """Real traffic we took in (test binds and refused messages left out), in the `days` before `now`
    (now = the end of a custom date range, or the current time)."""
    qs = M.objects.filter(created_at__gte=_since(days, now), test=False).exclude(status=M.REFUSED)
    return qs.filter(created_at__lt=now) if now else qs


def _in_period(days, label=None):
    """'in the last 7 days', or 'from 1 Mar – 31 Mar 2026' for a custom range."""
    if label:
        return f"in {label}"
    return f"in the last {days:g} days" if isinstance(days, (int, float)) else f"in the last {days} days"


def _money(rev, cost):
    rev, cost = rev or ZERO, cost or ZERO
    margin = rev - cost
    return {"revenue": rev, "cost": cost, "margin": margin,
            "margin_pct": round(float(100 * margin / rev), 1) if rev else None}


def _sums(qs, *group):
    return qs.values(*group).annotate(
        n=Count("pk"), revenue=Sum("charged"), cost=Sum("buy_rate", filter=Q(vendor__isnull=False)))


def _names(ids):
    return {a.pk: str(a) for a in Account.objects.filter(pk__in={i for i in ids if i})}


def _country_names(ids):
    from core.models import Country
    return {c.pk: str(c) for c in Country.objects.filter(pk__in={i for i in ids if i})}


def summary(days=7, now=None, label=None):
    """Totals, losing routes, each company's result both ways, and easy wins, for the `days` days before
    `now` (default: up to the current time). `label` names a custom range in the sentences."""
    qs = _live(days, now)
    t = qs.aggregate(n=Count("pk"), revenue=Sum("charged"), cost=Sum("buy_rate", filter=Q(vendor__isnull=False)))
    total = {"messages": t["n"], **_money(t["revenue"], t["cost"])}

    routes = list(_sums(qs, "customer_id", "country_id", "vendor_id"))
    names = _names([r["customer_id"] for r in routes] + [r["vendor_id"] for r in routes])
    countries = _country_names([r["country_id"] for r in routes])
    for r in routes:
        r.update(_money(r["revenue"], r["cost"]))
        r["supplier"], r["client"] = names.get(r["customer_id"], "?"), names.get(r["vendor_id"], "Not sent on")
        r["country"] = countries.get(r["country_id"], "Unknown country")
        r["per_message"] = r["margin"] / r["n"] if r["n"] else ZERO
    losing = sorted([r for r in routes if r["margin"] < 0], key=lambda r: r["margin"])
    earning = sorted([r for r in routes if r["margin"] > 0], key=lambda r: -r["margin"])

    companies = both_ways(qs, names)
    wins = opportunities(days, now, routes=routes)
    return {"days": days, "total": total, "losing": losing[:25], "losing_total": sum((r["margin"] for r in losing), ZERO),
            "top": earning[:10], "companies": companies, "opportunities": wins,
            "worth_a_look": worth_a_look(total, losing, companies, wins, days, label)}


def both_ways(qs, names=None):
    """Each company's margin as a supplier (traffic they send us) and as a client (traffic we send them),
    so a company we lose money on one way can be seen to make it back the other way."""
    as_supplier = {r["customer_id"]: r for r in _sums(qs, "customer_id")}
    as_client = {r["vendor_id"]: r for r in _sums(qs.filter(vendor__isnull=False), "vendor_id")}
    ids = set(as_supplier) | set(as_client)
    names = names or {}
    missing = ids - set(names)
    if missing:
        names = {**names, **_names(missing)}
    out = []
    for pk in ids:
        s, c = as_supplier.get(pk), as_client.get(pk)
        ms = _money(s["revenue"], s["cost"])["margin"] if s else ZERO
        mc = _money(c["revenue"], c["cost"])["margin"] if c else ZERO
        out.append({"account_id": pk, "company": names.get(pk, "?"),
                    "sent_us": s["n"] if s else 0, "margin_as_supplier": ms,
                    "we_sent_them": c["n"] if c else 0, "margin_as_client": mc,
                    "both": bool(s and c), "total": ms + mc})
    return sorted(out, key=lambda r: r["total"])


def _delivery(vendor_ids, country_id, days):
    if not vendor_ids:
        return {}
    return {vid: pct for vid, (n, pct) in _count_delivery(vendor_ids, country_id, days * 24).items() if n >= MIN_VOLUME}


def options(customer_id, country_id, network_id=None, days=7, now=None):
    """What-if for one supplier and country: every client with a rate, the margin per message on each,
    their delivered %, and what moving all of this traffic there would do to the month's margin.
    Read-only: it suggests, a person changes the route plan."""
    c = Customer.objects.select_related("account", "route_plan").filter(account_id=customer_id).first()
    if not c:
        return {"found": False, "note": "That company doesn't send us outbound SMS (it isn't an outbound supplier)."}
    from core.models import Country
    country = Country.objects.filter(pk=country_id).first()
    if not country:
        return {"found": False, "note": "Unknown country."}
    network = None
    if network_id:
        from .models import Network
        network = Network.objects.filter(pk=network_id).first()
    sell = rate_for(SellRate, c.account_id, country, network)
    qs = _live(days, now).filter(customer_id=c.account_id, country=country)
    if network:
        qs = qs.filter(network=network)
    t = qs.aggregate(n=Count("pk"), revenue=Sum("charged"), cost=Sum("buy_rate", filter=Q(vendor__isnull=False)),
                     carried=Count("pk", filter=Q(vendor__isnull=False)))
    per_day = t["n"] / days if days else 0
    month = Decimal(str(round(per_day * DAYS_IN_MONTH)))
    now_cost = (t["cost"] / t["carried"]) if t["carried"] and t["cost"] is not None else None
    used = {r["vendor_id"]: r["n"] for r in qs.filter(vendor__isnull=False).values("vendor_id").annotate(n=Count("pk"))}

    vendors = {v.account_id: v for v in Vendor.objects.select_related("account")}
    up = set(VendorBind.objects.filter(enabled=True, bound=True).values_list("account_id", flat=True))
    has_bind = set(VendorBind.objects.filter(enabled=True).values_list("account_id", flat=True))
    routable = {x.vendor_id for x in candidates(c, country, network, sell, rank=False)} if sell is not None else set()
    delivery = _delivery(list(vendors), country.pk, days)
    by_delivery = c.charge_on == Customer.DELIVERED

    rows = []
    for vid, v in vendors.items():
        buy = rate_for(BuyRate, vid, country, network)
        if buy is None:
            continue
        pct = delivery.get(vid)
        per_msg = None
        if sell is not None:
            # Charged only on delivery: we earn on the delivered share but pay the client for every message.
            earn = sell * Decimal(str(pct / 100)) if by_delivery and pct is not None else sell
            per_msg = earn - buy
        change = (now_cost - buy) * month if now_cost is not None else None
        uses = vid in routable
        if uses:
            why = "Yes" if vid in up else "Yes, but its bind is down right now"
        elif not v.enabled:
            why = "No: this client is switched off"
        elif vid not in has_bind:
            why = "No: no bind set up to this client"
        elif sell is None:
            why = "No: the supplier has no rate for this country"
        elif not c.allow_loss and buy >= sell:
            why = "No: below cost, and Allow routing at a loss is off"
        else:
            why = "No: not in the supplier's route plan"
        rows.append({"client_id": vid, "client": str(v.account), "buy_rate": buy, "margin_per_message": per_msg,
                     "loss": per_msg is not None and per_msg < 0, "delivered_pct": pct,
                     "messages_carried": used.get(vid, 0), "enabled": v.enabled, "bind_up": vid in up,
                     "routing_uses_it": uses, "routing_note": why,
                     "month_margin_if_all_here": per_msg * month if per_msg is not None else None,
                     "month_change_vs_now": change})
    rows.sort(key=lambda r: (r["buy_rate"], -(r["delivered_pct"] or 0)))
    margin = _money(t["revenue"], t["cost"])
    return {"found": True, "supplier": str(c.account), "supplier_id": c.account_id, "country": str(country),
            "country_id": country.pk, "network": str(network) if network else None,
            "sell_rate": sell, "charged_on": c.get_charge_on_display(),
            "route_plan": str(c.route_plan) if c.route_plan else "Least cost, all clients",
            "allow_loss": c.allow_loss, "days": days, "messages": t["n"], "per_day": round(per_day, 1),
            "month_estimate": int(month), "now_avg_cost": now_cost, **margin,
            "month_margin_now": (margin["margin"] / Decimal(str(days)) * DAYS_IN_MONTH) if days else ZERO,
            "clients": rows}


def opportunities(days=7, now=None, routes=None, limit=10):
    """Busy supplier/country pairs where a cheaper client with about the same delivery exists.
    Gain = (what we pay now on average - that client's rate) x a month of this traffic."""
    if routes is None:
        routes = list(_sums(_live(days, now), "customer_id", "country_id", "vendor_id"))
    pairs = {}
    for r in routes:
        if not r["country_id"] or not r["vendor_id"]:
            continue
        p = pairs.setdefault((r["customer_id"], r["country_id"]), {"n": 0, "cost": ZERO, "by": {}})
        p["n"] += r["n"]
        p["cost"] += r["cost"] or ZERO
        p["by"][r["vendor_id"]] = r["n"]
    busy = sorted(((k, p) for k, p in pairs.items() if p["n"] >= MIN_VOLUME), key=lambda kp: -kp[1]["n"])[:30]
    if not busy:
        return []
    enabled = set(Vendor.objects.filter(enabled=True).values_list("account_id", flat=True))
    with_binds = set(VendorBind.objects.filter(enabled=True).values_list("account_id", flat=True))
    usable = enabled & with_binds
    names = _names([k[0] for k, _ in busy] + list(usable) + [v for _, p in busy for v in p["by"]])
    countries = _country_names([k[1] for k, _ in busy])
    out = []
    for (cid, country_id), p in busy:
        avg = p["cost"] / p["n"]
        main = max(p["by"], key=p["by"].get)
        delivery = _delivery(list(usable | {main}), country_id, days)
        bar = delivery.get(main)
        best = None
        for vid in usable:
            buy = rate_for(BuyRate, vid, country_id, None)
            if buy is None or buy >= avg:
                continue
            pct = delivery.get(vid)
            if bar is not None and (pct is None or pct < bar - QUALITY_SLACK):
                continue  # cheaper but delivers worse (or unproven) than what we use now
            if best is None or buy < best[1]:
                best = (vid, buy, pct)
        if not best:
            continue
        month = Decimal(str(round(p["n"] / days * DAYS_IN_MONTH)))
        out.append({"supplier_id": cid, "supplier": names.get(cid, "?"), "country_id": country_id,
                    "country": countries.get(country_id, "?"), "messages": p["n"], "avg_cost_now": avg,
                    "main_client": names.get(main, "?"),
                    "main_client_delivered_pct": bar, "cheaper_client_id": best[0],
                    "cheaper_client": names.get(best[0], "?"), "cheaper_rate": best[1],
                    "cheaper_delivered_pct": best[2], "month_gain": (avg - best[1]) * month})
    return sorted(out, key=lambda o: -o["month_gain"])[:limit]


def worth_a_look(total, losing, companies, wins, days, label=None):
    """A few plain sentences, for the folded Summary and the AI's answer. Neutral words on purpose: running a
    route below cost is often a choice (to win return traffic or a customer), not a mistake."""
    notes = []
    if total["messages"] == 0:
        return [f"No live outbound SMS {_in_period(days, label)}, so there's nothing to judge yet."]
    if losing:
        worst = losing[0]
        notes.append(f"{len(losing)} route{'s' if len(losing) != 1 else ''} ran below cost, "
                     f"{-sum((r['margin'] for r in losing), ZERO):.2f} in total. The largest: {worst['supplier']} to "
                     f"{worst['country']} through {worst['client']} ({worst['margin']:.2f} on {worst['n']:,} messages).")
    for co in companies:
        if co["both"] and co["margin_as_supplier"] < 0 < co["total"]:
            notes.append(f"{co['company']} runs {-co['margin_as_supplier']:.2f} below cost on what they send us, "
                         f"and the traffic we send them earns {co['margin_as_client']:.2f}, so overall they're "
                         f"{co['total']:.2f} up.")
        elif co["total"] < 0:
            notes.append(f"{co['company']} is {-co['total']:.2f} below cost overall"
                         + (" (both directions together)." if co["both"] else "."))
    if wins:
        w = wins[0]
        notes.append(f"Easiest win: {w['supplier']} to {w['country']} could earn about {w['month_gain']:.2f} more a "
                     f"month on {w['cheaper_client']} at {w['cheaper_rate']}, with similar delivery. "
                     "Change it on Route plans if you want to.")
    thin = total["margin_pct"]
    if thin is not None and thin < 2:
        notes.append(f"Overall margin is only {thin}%.")
    return notes[:6] or ["Every route ran above cost in this period, and no cheaper client with similar delivery was found."]
