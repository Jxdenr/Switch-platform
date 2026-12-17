"""Money in / money out per SMS before and after a routing change the AI prepares.

Shown with every routing proposal (set_route_vendor, set_route_share, set_route_priority), so the person sees what a change does
to the margin before they press Confirm. Rates are read the way routing reads them (wholesale.engine.rate_for:
a network's own rate beats the country's), and the volume is the last 7 days of SMS on that plan and country.
Advice only: some routes run at a loss or break-even on purpose, so nothing here blocks a change.

Naming: in the code a wholesale "customer" sends us traffic (a Supplier on screen) and a "vendor" is who we send
it to (a Client on screen).
"""
from datetime import timedelta
from django.utils import timezone

DAYS = 7


def _fmt(v):
    return "no rate" if v is None else f"{v.normalize():f}" if v == v.to_integral() else f"{v:.5f}".rstrip("0")


def _suppliers_on(plan):
    from wholesale.models import Customer
    return list(Customer.objects.filter(route_plan=plan).select_related("account"))


def _volume(entry, vendor_id):
    from wholesale.models import OutboundMessage
    qs = OutboundMessage.objects.filter(customer__wholesale_customer__route_plan=entry.plan, vendor_id=vendor_id,
                                        created_at__gte=timezone.now() - timedelta(days=DAYS))
    if entry.country_id:
        qs = qs.filter(country_id=entry.country_id)
    if entry.network_id:
        qs = qs.filter(network_id=entry.network_id)
    return qs.count()


def per_sms(entry, vendor_id):
    """[(supplier name, money in, money out, margin)] for SMS on this entry's destination sent via vendor_id."""
    from crm.models import Account
    from wholesale.engine import rate_for
    from wholesale.models import BuyRate, SellRate
    vendor = Account.objects.filter(pk=vendor_id).first()
    out = []
    for c in _suppliers_on(entry.plan):
        sell = rate_for(SellRate, c.account, entry.country, entry.network)
        buy = rate_for(BuyRate, vendor, entry.country, entry.network) if vendor else None
        margin = sell - buy if sell is not None and buy is not None else None
        out.append((str(c.account), sell, buy, margin))
    return out


def lines(entry, after):
    """Plain lines for the person, or [] when there's nothing to price (no Suppliers on the plan, all countries)."""
    if not entry.country_id:
        return ["This entry covers every country, so there's no single price to compare. Check the SMS margins page."]
    suppliers = _suppliers_on(entry.plan)
    if not suppliers:
        return [f"No Supplier uses route plan {entry.plan} yet, so no traffic or money changes for now."]
    old_vendor = entry.vendor_id
    new_vendor = after.get("vendor_id", old_vendor)
    sent = _volume(entry, old_vendor)
    out = []
    if new_vendor != old_vendor:
        before, now = per_sms(entry, old_vendor), per_sms(entry, new_vendor)
        for (name, sell, b_buy, b_m), (_, _, a_buy, a_m) in zip(before, now):
            line = (f"{name}: money in {_fmt(sell)} per SMS. Money out {_fmt(b_buy)} → {_fmt(a_buy)}. "
                    f"Margin {_fmt(b_m)} → {_fmt(a_m)} per SMS")
            if b_m is not None and a_m is not None and sent:
                line += f" (about {_fmt((a_m - b_m) * sent)} a week on last week's {sent} SMS)"
            out.append(line + ".")
            if a_buy is None:
                out.append("The new Client has no rate for this destination, so routing won't use it until it has one.")
    else:
        for name, sell, buy, m in per_sms(entry, old_vendor):
            out.append(f"{name} via {entry.vendor}: money in {_fmt(sell)}, money out {_fmt(buy)}, margin {_fmt(m)} "
                       "per SMS.")
        others = entry.plan.entries.filter(country_id=entry.country_id, network_id=entry.network_id) \
            .exclude(pk=entry.pk).select_related("vendor")
        for o in others:
            for name, sell, buy, m in per_sms(o, o.vendor_id):
                out.append(f"Compare {name} via {o.vendor} ({o.share or 0}% share): margin {_fmt(m)} per SMS.")
        out.append(f"Last {DAYS} days: {sent} SMS went via {entry.vendor} on this route.")
    if any(m is not None and m < 0 for *_, m in per_sms(entry, new_vendor)):
        out.append("After this change the route runs at a loss. That can be on purpose; it's your call.")
    return out[:12]
