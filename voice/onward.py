"""Calls to any number (termination): carrying a Supplier's calls on to Clients.

A Supplier that sends us a full stream sends calls for numbers that aren't ours too. Normally we send
those back with their send-back code. With "Carry their calls to numbers that aren't ours" on
(Account.voice_onward) we carry them instead, least cost first unless a voice plan sets another order:

1. The country (and network, when the shared prefix list knows it) of the number dialled.
2. Money in: the Supplier's Calls rate card (Money in) for it. No price = we don't carry it.
3. Clients: those with "Takes calls to any number" on, a Calls rate card (Money out) price in the same
   currency, and at least one usable termination IP. Cheapest first. A Client dearer than the Money in
   is left out unless the Supplier allows it (then they go last under least cost). A Client at its "Max calls at once"
   is left out.
4. The switch tries them in that order (voice/dialplan.py): the next Client only when the one before
   failed in a way that means "try elsewhere" (not when the person called was busy or the caller hung up).

Every step is optional and off by default: with nothing set, nothing changes.
"""
import random
from dataclasses import dataclass, field

from django.conf import settings
from django.db.models import Q

# How many Clients one call may try, and how many addresses of each.
MAX_CLIENTS = getattr(settings, "VOICE_ONWARD_MAX_CLIENTS", 4)
MAX_TARGETS_PER_CLIENT = 3

# FreeSWITCH hangup causes after which the next Client is tried (continue_on_fail). Left out on purpose:
# USER_BUSY (486, the person is on the phone), NO_ANSWER (it rang out: a second ring would only keep the
# caller waiting), ORIGINATOR_CANCEL (the caller hung up) and NORMAL_CLEARING.
RETRY_CAUSES = ",".join([
    "NORMAL_TEMPORARY_FAILURE", "DESTINATION_OUT_OF_ORDER", "NETWORK_OUT_OF_ORDER", "RECOVERY_ON_TIMER_EXPIRE",
    "NO_ROUTE_DESTINATION", "NO_ROUTE_TRANSIT_NET", "UNALLOCATED_NUMBER", "SWITCH_CONGESTION",
    "NORMAL_CIRCUIT_CONGESTION", "SERVICE_UNAVAILABLE", "CALL_REJECTED", "BEARERCAPABILITY_NOTAVAIL",
    "INCOMPATIBLE_DESTINATION", "REQUESTED_CHAN_UNAVAIL", "NO_USER_RESPONSE", "FACILITY_REJECTED",
    "EXCHANGE_ROUTING_ERROR", "INVALID_NUMBER_FORMAT", "GATEWAY_DOWN", "INTERWORKING", "MANDATORY_IE_MISSING",
    "SERVICE_NOT_IMPLEMENTED", "FACILITY_NOT_IMPLEMENTED", "CHAN_NOT_IMPLEMENTED", "PROTOCOL_ERROR",
])


@dataclass
class Leg:
    client_id: int
    client: str
    rate: object  # Money out per minute
    targets: list = field(default_factory=list)
    dearer: bool = False
    trunk_bridge: str = ""
    trunk: str = ""


@dataclass
class Plan:
    """Where one call may go. legs is empty when there is nowhere: reason says why."""
    supplier_id: int
    country: object = None
    network: object = None
    rate_in: object = None
    currency: str = ""
    legs: list = field(default_factory=list)
    reason: str = ""
    skipped: list = field(default_factory=list)  # (client, why) for the page that explains a route
    mode: str = "Least cost"


def order_legs(legs, mode, entries, rng=random):
    """Apply preferences only to eligible Clients. Preserve least cost for ties and fallback."""
    ordered = sorted(legs, key=lambda leg: (leg.rate, leg.client_id))
    rules = {entry.client_id: entry for entry in entries}
    if mode == "priority":
        ordered.sort(key=lambda leg: rules[leg.client_id].priority if leg.client_id in rules else float("inf"))
    elif mode == "split":
        weights = [rules[leg.client_id].share if leg.client_id in rules else 0 for leg in ordered]
        if any(weights):
            first = rng.choices(ordered, weights=weights)[0]
            ordered.remove(first)
            ordered.insert(0, first)
    return ordered


def plan(supplier, dialled, at=None, *, live_counts=True, caller=""):
    """The route for one call from `supplier` to `dialled` (international format). Runs inside the
    Supplier's portal."""
    from crm.models import Account, TerminationIp
    from inventory import ratecards
    from wholesale.engine import lookup
    from .routing import trunk_route

    p = Plan(supplier_id=supplier.pk)
    country, network = lookup(dialled)
    p.country, p.network = country, network
    if not country:
        p.reason = "The number dialled doesn't start with any country's code"
        return p
    money_in = ratecards.price(supplier.pk, ratecards.IN, country.pk, dialled, at=at, channel=ratecards.VOICE)
    if not money_in:
        p.reason = f"{country.name} isn't on {supplier}'s Calls rate card (Money in), so there's no price to carry it"
        return p
    p.rate_in, p.currency = money_in
    # Numbers Clients only ever get calls to the numbers we gave them, never carried-on calls.
    clients = list(Account.objects.filter(is_client=True, client_kind__in=Account.ROUTE_KINDS,
                                          voice_termination=True, active=True)
                   .exclude(pk=supplier.pk).order_by("pk"))
    if not clients:
        p.reason = "No Client set up as a wholesale route has \"Takes calls to any number\" switched on"
        return p
    from .models import VoicePlan
    candidates = VoicePlan.objects.filter(supplier=supplier, country=country).filter(
        Q(network__isnull=True) | Q(network=network)).prefetch_related("entries")
    matches = [row for row in candidates if dialled.startswith(row.prefix)]
    rule = max(matches, key=lambda row: (len(row.prefix), row.network_id is not None), default=None)
    blocked = {entry.client_id for row in matches for entry in row.entries.all() if entry.blocked}
    if rule:
        p.mode = rule.get_mode_display()
    trunks = {e.client_id: e.trunk for e in rule.entries.all()} if rule else {}
    ips = {}
    for t in TerminationIp.objects.filter(account__in=clients).order_by("priority", "pk"):
        ips.setdefault(t.account_id, []).append(t)
    busy = live_calls([c.pk for c in clients if c.voice_channels]) if live_counts else {}
    eligible = []
    for c in clients:
        if c.pk in blocked:
            p.skipped.append((c, "blocked by voice plan"))
            continue
        out = ratecards.price(c.pk, ratecards.OUT, country.pk, dialled, at=at, channel=ratecards.VOICE)
        if not out:
            p.skipped.append((c, f"{country.name} isn't on their Calls rate card"))
            continue
        if out[1] != p.currency:
            p.skipped.append((c, f"their price is in {out[1]}, the Supplier pays in {p.currency}"))
            continue
        trunk = trunks.get(c.pk, "")
        targets, bridge = trunk_route(dialled, ips.get(c.pk, []), MAX_TARGETS_PER_CLIENT,
                                      caller=caller, trunk=trunk)
        if not targets:
            p.skipped.append((c, f"no termination IP we can send calls to on trunk {trunk or 'Main'}"))
            continue
        if c.voice_channels and busy.get(c.pk, 0) >= c.voice_channels:
            p.skipped.append((c, f"at their limit of {c.voice_channels} calls at once"))
            continue
        leg = Leg(c.pk, str(c), out[0], targets, dearer=out[0] > p.rate_in, trunk_bridge=bridge, trunk=trunk)
        if leg.dearer and not supplier.voice_allow_loss:
            p.skipped.append((c, f"costs {out[0]} a minute, more than the {p.rate_in} the Supplier pays"))
            continue
        eligible.append(leg)
    p.legs = order_legs(eligible, rule.mode if rule else "lcr", rule.entries.all() if rule else [])[:MAX_CLIENTS]
    if not p.legs:
        p.reason = f"No Client can take calls to {country.name} right now" + (
            ": " + "; ".join(f"{c}: {why}" for c, why in p.skipped[:4]) if p.skipped else "")
    return p


def live_calls(client_ids):
    """Calls each Client has right now (we said yes and the call hasn't ended)."""
    from django.db.models import Count
    from .models import ActiveCall
    from .routing import stale_before
    if not client_ids:
        return {}
    return dict(ActiveCall.objects.filter(client_id__in=client_ids, started_at__gte=stale_before())
                .values_list("client_id").annotate(n=Count("pk")).values_list("client_id", "n"))


def increments(account, field="voice_increment"):
    """(first, next) seconds from the Supplier's "Billing increment for calls we carry on", or with
    field="voice_increment_out" the Client's "Billing increment they charge us"."""
    try:
        first, nxt = (int(x) for x in (getattr(account, field, "") or "1/1").split("/"))
        return first, nxt
    except ValueError:
        return 1, 1
