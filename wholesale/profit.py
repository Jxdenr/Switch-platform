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
    """'in the last 7 days', or 'in 1 Mar – 31 Mar 2026' for a custom range."""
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
    checked = sum(1 for (_, ctry), n in _pair_sizes(routes).items() if ctry and n >= MIN_VOLUME)
    return {"checked": checked, "days": days, "total": total, "losing": losing[:25], "losing_total": sum((r["margin"] for r in losing), ZERO),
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
        fix = None
        if uses:
            why = "Yes" if vid in up else "Yes, but its bind is down right now"
        elif not v.enabled:
            why = "No: this client is switched off"
            fix = ("Switch it on", f"/wholesale/accounts/{vid}/")
        elif vid not in has_bind:
            why = "No: no bind set up to this client"
            fix = ("Set up a bind", f"/accounts/{vid}/vendor-bind/new/")
        elif sell is None:
            why = "No: the supplier has no rate for this country"
        elif not c.allow_loss and buy >= sell:
            why = "No: below cost, and Allow routing at a loss is off"
        else:
            why = "No: not in the supplier's route plan"
        rows.append({"client_id": vid, "client": str(v.account), "buy_rate": buy, "margin_per_message": per_msg,
                     "loss": per_msg is not None and per_msg < 0, "delivered_pct": pct,
                     "messages_carried": used.get(vid, 0), "enabled": v.enabled, "bind_up": vid in up,
                     "routing_uses_it": uses, "routing_note": why, "fix": fix,
                     # Could carry it after a route plan change alone (on, has a bind, not below cost unless allowed)
                     "usable": v.enabled and vid in has_bind and per_msg is not None and (c.allow_loss or buy < sell),
                     "month_margin_if_all_here": per_msg * month if per_msg is not None else None,
                     "month_change_vs_now": change})
    rows.sort(key=lambda r: (r["buy_rate"], -(r["delivered_pct"] or 0)))
    margin = _money(t["revenue"], t["cost"])
    month_now = (margin["margin"] / Decimal(str(days)) * DAYS_IN_MONTH) if days else ZERO
    verdict = _verdict(c, country, sell, rows, t["n"], t["carried"], days, month)
    return {"found": True, "verdict": verdict, "supplier": str(c.account), "supplier_id": c.account_id, "country": str(country),
            "country_id": country.pk, "network": str(network) if network else None,
            "sell_rate": sell, "charged_on": c.get_charge_on_display(),
            "route_plan": str(c.route_plan) if c.route_plan else "Least cost, all clients",
            "allow_loss": c.allow_loss, "days": days, "messages": t["n"], "per_day": round(per_day, 1),
            "month_estimate": int(month), "now_avg_cost": now_cost, **margin,
            "month_margin_now": month_now, "clients": rows}


def _pct(p):
    return f"{p:.0f}% delivered" if p is not None else "delivery not proven yet"


def _verdict(c, country, sell, rows, messages, carried, days, month=ZERO):
    """One plain answer for the what-if: the best move, that we're already on it, or what blocks it and
    where to fix that. tone: good (there's a gain), ok (nothing to change), warn (blocked). Advice only."""
    sup, where = str(c.account), str(country)
    if sell is None:
        return {"tone": "warn", "title": f"{sup} has no rate for {where}",
                "text": f"Their messages to {where} are refused, so there's nothing to compare yet. "
                        "Add a rate on their Outbound SMS tab first.",
                "link": ("Add a rate", f"/wholesale/accounts/{c.account_id}/")}
    if not rows:
        return {"tone": "warn", "title": f"No client has a rate for {where}",
                "text": "Add a rate on a client's Outbound SMS tab, then this shows what each would earn.",
                "link": None}
    usable = [r for r in rows if r["usable"]]
    if not usable:
        r = next((r for r in rows if r["fix"]), None)
        state = r and ("is switched off" if not r["enabled"] else "has no bind yet")
        return {"tone": "warn", "title": f"No client can carry {where} for {sup} yet",
                "text": (f"{r['client']} has the best rate but {state}." if r else
                         "Every client with a rate is below cost, and Allow routing at a loss is off."),
                "link": r["fix"] if r else ("Supplier settings", f"/wholesale/accounts/{c.account_id}/")}
    main = max(rows, key=lambda r: r["messages_carried"]) if carried else None
    bar = main["delivered_pct"] if main else None
    fair = [r for r in usable if bar is None or r["delivered_pct"] is None or r["delivered_pct"] >= bar - QUALITY_SLACK]
    best = max(fair or usable, key=lambda r: (r["margin_per_message"], r["delivered_pct"] or 0))
    blocked = [r for r in rows if not r["usable"] and r["fix"] and r["margin_per_message"] is not None
               and r["margin_per_message"] > best["margin_per_message"]]
    extra = ""
    if blocked:
        b = blocked[0]
        state = "is switched off" if not b["enabled"] else "has no bind yet"
        more = (b["margin_per_message"] - best["margin_per_message"]) * month
        extra = (f" {b['client']} is cheaper still ({b['buy_rate']:.5f}) but {state}"
                 + (f": about {more:.2f} a month more once it can carry it." if messages else "."))
    if not messages:
        return {"tone": "ok", "title": f"No live traffic to {where} {_in_period(days)}",
                "text": f"Best margin if it starts: {best['client']} at {best['margin_per_message']:.5f} a message "
                        f"({_pct(best['delivered_pct'])}).{extra}",
                "link": blocked[0]["fix"] if blocked else None}
    live = [r for r in usable if r["routing_uses_it"] and r["bind_up"]]
    if not live and any(r["routing_uses_it"] for r in usable):
        # Every Client routing would pick has its bind down: "already on the best client" would hide that
        # nothing can carry this traffic right now.
        down = [r["client"] for r in usable if r["routing_uses_it"]]
        return {"tone": "warn", "title": f"Nothing can carry {where} for {sup} right now",
                "text": f"Every Client in the route plan for {where} has its bind down ({', '.join(down[:4])}"
                        f"{', …' if len(down) > 4 else ''}). Check those binds first; until one is back up these "
                        "messages wait or fail.",
                "link": ("Open binds", "/binds/")}
    share = best["messages_carried"] / carried if carried else 0
    gain = best["month_change_vs_now"]
    if share >= 0.9 or gain is None or gain <= 0:
        return {"tone": "ok", "title": f"Already on the best client: {best['client']}",
                "text": f"It carries {share:.0%} of this traffic at {best['margin_per_message']:.5f} a message "
                        f"({_pct(best['delivered_pct'])}).{extra}",
                "link": blocked[0]["fix"] if blocked else None}
    how = (f"Send all of it to {best['client']}" if best["messages_carried"]
           else f"Move it to {best['client']}")
    now_part = (f" {main['client']} carries most of it now ({main['buy_rate']:.5f}, {_pct(bar)})."
                if main and main is not best else " It's split with other clients now.")
    return {"tone": "good", "title": f"{how}: about {gain:.2f} more a month",
            "text": f"{best['client']} costs {best['buy_rate']:.5f} with {_pct(best['delivered_pct'])}.{now_part} "
                   f"{extra.strip()}",
            "link": ("Open Route plans", "/wholesale/routes/")}


def whatif_choices(days=30, now=None):
    """For the what-if dropdowns: each supplier with the countries worth comparing (they have a rate there or
    sent traffic there), busiest first, and whether any client has a rate there. So a pick never dead-ends
    without saying why."""
    from core.models import Country
    sells = {}
    for acc_id, cid in SellRate.objects.values_list("account_id", "country_id"):
        sells.setdefault(acc_id, set()).add(cid)
    traffic = {}
    for r in _live(days, now).values("customer_id", "country_id").annotate(n=Count("pk")):
        if r["country_id"]:
            traffic.setdefault(r["customer_id"], {})[r["country_id"]] = r["n"]
    bought = set(BuyRate.objects.values_list("country_id", flat=True))
    ids = set().union(*sells.values(), *[set(t) for t in traffic.values()]) if (sells or traffic) else set()
    names = {c.pk: c.name for c in Country.objects.filter(pk__in=ids)}
    out = []
    for c in Customer.objects.select_related("account").order_by("account__title"):
        mine, seen = sells.get(c.account_id, set()), traffic.get(c.account_id, {})
        rows = [{"id": cid, "name": names.get(cid, "?"), "per_day": round(seen.get(cid, 0) / days, 1),
                 "rate": cid in mine, "clients": cid in bought} for cid in mine | set(seen)]
        rows.sort(key=lambda r: (-r["per_day"], r["name"]))
        out.append({"id": c.account_id, "name": str(c.account), "countries": rows})
    return out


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
    all_clients = set(Vendor.objects.values_list("account_id", flat=True))
    enabled = set(Vendor.objects.filter(enabled=True).values_list("account_id", flat=True))
    with_binds = set(VendorBind.objects.filter(enabled=True).values_list("account_id", flat=True))
    usable = enabled & with_binds
    names = _names([k[0] for k, _ in busy] + list(all_clients) + [v for _, p in busy for v in p["by"]])
    countries = _country_names([k[1] for k, _ in busy])
    # Every country-wide buy price at once (one query, not one per client per route).
    country_buy = {}
    for acc, ctry, rate in (BuyRate.objects.filter(network__isnull=True, country_id__in={k[1] for k, _ in busy})
                            .order_by("-pk").values_list("account_id", "country_id", "rate")):
        country_buy.setdefault((acc, ctry), rate)
    out = []
    for (cid, country_id), p in busy:
        avg = p["cost"] / p["n"]
        main = max(p["by"], key=p["by"].get)
        delivery = _delivery(list(all_clients | {main}), country_id, days)
        bar = delivery.get(main)
        best = {}  # True: can carry it after a route plan change; False: needs a bind or switching on first
        for vid in all_clients:
            buy = country_buy.get((vid, country_id))
            if buy is None or buy >= avg:
                continue
            pct = delivery.get(vid)
            ready = vid in usable
            if bar is not None and pct is not None and pct < bar - QUALITY_SLACK:
                continue  # cheaper but delivers worse than what we use now
            if ready and bar is not None and pct is None:
                continue  # cheaper but unproven, while what we use now is proven
            if best.get(ready) is None or buy < best[ready][1]:
                best[ready] = (vid, buy, pct)
        month = Decimal(str(round(p["n"] / days * DAYS_IN_MONTH)))
        for ready, (vid, buy, pct) in best.items():
            if not ready and True in best and best[True][1] <= buy:
                continue  # a ready client is as cheap: no need to mention the blocked one
            split = len(p["by"]) > 1
            if ready:
                kind = "consolidate" if vid == main else "switch"
                action = (f"Send all of it to {names.get(vid, '?')} instead of splitting it" if kind == "consolidate"
                          else f"Move it to {names.get(vid, '?')}")
                fix = ("Open Route plans", "/wholesale/routes/")
            else:
                kind = "blocked"
                why = "is switched off" if vid not in enabled else "has no bind yet"
                action = f"{names.get(vid, '?')} is cheaper but {why}"
                fix = (("Switch it on", f"/wholesale/accounts/{vid}/") if vid not in enabled
                       else ("Set up a bind", f"/accounts/{vid}/vendor-bind/new/"))
            out.append({"supplier_id": cid, "supplier": names.get(cid, "?"), "country_id": country_id,
                        "country": countries.get(country_id, "?"), "messages": p["n"], "avg_cost_now": avg,
                        "main_client": names.get(main, "?"), "split_now": split,
                        "main_client_delivered_pct": bar, "cheaper_client_id": vid,
                        "cheaper_client": names.get(vid, "?"), "cheaper_rate": buy,
                        "cheaper_delivered_pct": pct, "month_gain": (avg - buy) * month,
                        "kind": kind, "ready": ready, "action": action, "fix": fix})
    # Ready-to-do moves first, then ones that need a bind or switching on, each biggest gain first.
    return sorted(out, key=lambda o: (not o["ready"], -o["month_gain"]))[:limit]


def _pair_sizes(routes):
    """Messages per supplier/country carried by a client: the routes the suggestions look at."""
    out = {}
    for r in routes:
        if r["vendor_id"]:
            k = (r["customer_id"], r["country_id"])
            out[k] = out.get(k, 0) + r["n"]
    return out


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
    ready = [w for w in wins if w["ready"]]
    if ready:
        w = ready[0]
        notes.append(f"Easiest win: {w['supplier']} to {w['country']} could earn about {w['month_gain']:.2f} more a "
                     f"month: {w['action'][0].lower() + w['action'][1:]} ({w['cheaper_rate']:.5f}, similar delivery). "
                     "Change it on Route plans if you want to.")
    elif wins:
        w = wins[0]
        notes.append(f"{w['supplier']} to {w['country']} could earn about {w['month_gain']:.2f} more a month, but "
                     f"{w['action'][0].lower() + w['action'][1:]}.")
    thin = total["margin_pct"]
    if thin is not None and thin < 2:
        notes.append(f"Overall margin is only {thin}%.")
    return notes[:6] or ["Every route ran above cost in this period, and no cheaper client with similar delivery was found."]
