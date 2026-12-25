"""Call setup: the voice switch (FreeSWITCH) asks us, for each new call, whether to take it and
where to send it. This is where the billing group's and the account's voice settings act:

* Origination IPs (supplier): when a supplier has any, their calls must come from one of them.
  An IP set to "Caller's number (A-number)" means we find our number by the caller ID instead
  of the number dialled.
* Allow partial number match (billing group): a dialled number that starts with one of the
  group's numbers counts as that number, e.g. 442079460000 also takes 4420794600001.
* Restrict overlapping calls / Max concurrent calls (billing group): refuse a call that would
  break them. Off unless set.
* Send-back code (supplier): a call to a number that isn't ours is refused with the code set on the
  supplier it came from (found by origination IP), so a supplier sending a whole country's traffic
  re-routes it. Their "also send back numbers we can't deliver" setting covers our own numbers that no
  client has, or whose client has no termination IP. Refusals are counted per country (sms/refusals.py).
* Carry their calls to numbers that aren't ours (supplier): instead of sending them back, carry them
  on to Clients that take calls to any number, cheapest first (voice/onward.py).
* Max new calls per second (supplier) and Max calls at once (client): refused with 503 above them.
* Phone menu (number): a number with a menu (IVR) is answered by it, client or not; the menu's
  choices decide where the call goes (voice/ivr.py). The range's limits still apply.
* Max duration (range or allocation): the switch hangs the call up when it is reached.
* Termination IPs (client): where we send the call, tried in their order (1 first). An address may
  carry a port (203.0.113.20:5080); anything that isn't a plain address or host name is skipped.
  Test and local copies only send calls to this machine and private addresses (core/environment.py).

Every one of these is optional: with nothing set, any call to a live, allocated number is taken.
"""
import logging
from ipaddress import ip_address
import re
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.environment import outbound_allowed
from core.iplock import ip_allowed
from core.tenancy import use_tenant
from crm.models import OriginationIp, TerminationIp
from inventory.models import Allocation, BillingGroup, Number
from inventory.services import normalise
from sms import refusals
from .models import ActiveCall

logger = logging.getLogger(__name__)


@dataclass
class Decision:
    allow: bool
    reason: str = ""
    sip_code: int = 200
    number: str = ""
    client: str = ""
    targets: list = field(default_factory=list)
    ivr: int = 0          # the phone menu that answers the call, if the number has one
    number_pk: int = 0
    max_seconds: int = 0  # hang up after this long (the range's Max duration), 0 = no limit
    legs: list = field(default_factory=list)  # calls carried on: one onward.Leg per Client, in order
    supplier_id: int = 0  # calls carried on, or to invalid numbers: the Supplier who sent it
    invalid: str = ""     # the number isn't a real number (voice/validity.py); a menu answers it

    trunk_bridge: str = ""
    trunk: str = ""
    return_last_bridge: bool = False

    @property
    def bridge(self):
        """FreeSWITCH bridge string: each target in order, `|` = try the next if one fails."""
        return self.trunk_bridge or trunk_route(self.number, self.targets, trunk=self.trunk)[1]

    def as_dict(self):
        d = {"action": "allow" if self.allow else "reject", "reason": self.reason, "sip_code": self.sip_code}
        if self.allow and self.legs:
            d.update(number=self.number, carried_on=True, clients=[
                {"client": leg.client, "rate_out": str(leg.rate), "targets": leg.targets} for leg in self.legs])
        elif self.allow and self.invalid:
            d.update(number=self.number, invalid=self.invalid, ivr=self.ivr)
        elif self.allow:
            d.update(number=self.number, client=self.client, targets=self.targets, bridge=self.bridge)
            if self.ivr:
                d["ivr"] = self.ivr
        return d


# A termination address: an IP or host name with an optional :port, or [IPv6]:port. Nothing else may
# reach the switch's bridge string, where `|`, `,` or `{` would change what it does.
TARGET_RE = re.compile(r"^(?:[A-Za-z0-9](?:[A-Za-z0-9.-]{0,252})|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?$")


def usable_targets(addresses):
    """Termination addresses safe to dial, in order. On a test copy, only ones it may reach."""
    out = []
    for a in addresses:
        a = (a or "").strip()
        if TARGET_RE.match(a) and outbound_allowed(a):
            out.append(a)
    return out


def _national(number):
    import phonenumbers

    try:
        parsed = phonenumbers.parse("+" + number, None)
    except phonenumbers.NumberParseException:
        return ""
    formatted = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.NATIONAL)
    return re.sub(r"[^0-9]", "", formatted)


def _caller_leg(caller, fmt):
    """Only emit a leg variable for a numeric caller and a known override."""
    if not fmt or not re.fullmatch(r"\+?[0-9]+", caller or ""):
        return ""
    digits = normalise(caller)
    if not re.fullmatch(r"[1-9][0-9]{0,14}", digits):
        return ""
    value = _national(digits) if fmt == "national" else {"digits": digits, "plus": "+" + digits}.get(fmt)
    if not value or not re.fullmatch(r"\+?[0-9]+", value):
        return ""
    return f"[origination_caller_id_number={value}]"


def trunk_route(number, addresses, limit=None, *, caller="", trunk=""):
    """Keep raw targets for the API and the original number for CDRs. Format only the SIP legs."""
    from core.trunks import valid_trunk
    if not valid_trunk(trunk):
        return [], ""
    targets, legs = [], []
    if not re.fullmatch(r"[0-9]+", number):
        return [], ""
    for address in addresses:
        if not isinstance(address, str) and getattr(address, "trunk", "") != trunk:
            continue
        if isinstance(address, str):  # direct IVR destination
            host, prefix, fmt, transport = address.strip(), "", "", ""
        else:
            host, prefix = address.ip.strip(), address.tech_prefix
            fmt, transport = address.number_format, address.transport
        # Imports and bulk updates can bypass form validation.
        if not TARGET_RE.fullmatch(host) or not outbound_allowed(host):
            continue
        if not re.fullmatch(r"[0-9#*+]{0,32}", prefix) or transport not in ("", "tcp"):
            continue
        if fmt == "national":
            digits = _national(number)
        else:
            digits = {"": number, "plus": "+" + number, "00": "00" + number}.get(fmt)
        if not digits or not re.fullmatch(r"\+?[0-9]+", digits):
            continue
        suffix = f";transport={transport}" if transport else ""
        targets.append(host)
        cli = _caller_leg(caller, getattr(address, "caller_id_format", ""))
        legs.append(f"{cli}sofia/external/{prefix}{digits}@{host}{suffix}")
        if limit and len(legs) >= limit:
            break
    return targets, "|".join(legs)


def find_number(dialled, *, tenant_id=None):
    """Our Number for a dialled number: exact match first, then the longest number of ours that it
    starts with, in groups that allow partial matches."""
    dest = normalise(dialled)
    if not dest:
        return None
    numbers = Number.unscoped.select_related("billing_group")
    if tenant_id is not None:
        numbers = numbers.filter(tenant_id=tenant_id)
    exact = numbers.filter(number=dest).first()
    if exact:
        return exact
    starts = [dest[:i] for i in range(len(dest) - 1, 5, -1)]
    hits = list(numbers.filter(number__in=starts, billing_group__allow_partial_match=True))
    return max(hits, key=lambda n: len(n.number)) if hits else None


def origin_ip(value):
    """Only bare IP literals can identify an origin or be compared to PostgreSQL inet."""
    if not isinstance(value, str) or not value or "%" in value:
        return ""
    try:
        return str(ip_address(value))
    except ValueError:
        return ""


def origin_for(from_ip):
    ip = origin_ip(from_ip)
    if not ip:
        return None
    return OriginationIp.unscoped.select_related("country", "account").filter(ip=ip).first()


def trunk_number(raw, origin):
    """Strip one exact trunk prefix before punctuation is lost. Keep explicit international numbers."""
    if origin is None:
        return raw
    value = (raw or "").removeprefix(origin.strip_prefix)
    if origin.number_format != "national" or value.lstrip().startswith(("+", "00")):
        return value
    import phonenumbers
    if not origin.country_id or not origin.country.iso2:
        return ""
    try:
        parsed = phonenumbers.parse(normalise(value), origin.country.iso2.upper())
    except phonenumbers.NumberParseException:
        return ""
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def match_origin(dialled, caller, origin):
    """The destination is already formatted. Format the caller only for A-number matching."""
    if origin is None:
        return find_number(dialled)
    target = trunk_number(caller, origin) if origin.ip_type == "A" else dialled
    return find_number(target, tenant_id=origin.tenant_id)


def identify(dialled, caller="", from_ip=""):
    origin = origin_for(from_ip)
    return match_origin(trunk_number(dialled, origin), caller, origin)


def stale_before():
    return timezone.now() - timedelta(hours=getattr(settings, "VOICE_MAX_CALL_HOURS", 4))


def _reject(reason, code):
    return Decision(False, reason, code)


def _send_back(reason, default, *, to, from_ip, supplier=None, tenant_id=None):
    """Refuse with the supplier's send-back code and count it. The supplier is found by the origination
    IP the call came from when the number isn't ours; with none, the old default code is used."""
    from_ip = origin_ip(from_ip)
    if supplier is None and from_ip:
        o = OriginationIp.unscoped.select_related("account").filter(ip=from_ip).first()
        supplier, tenant_id = (o.account, o.tenant_id) if o else (None, None)
    if supplier is None:
        return _reject(reason, default)
    code = refusals.sip_code(supplier, default)
    try:
        refusals.note(tenant_id=tenant_id, supplier_id=supplier.pk, number=normalise(to) or "", channel="voice",
                      code=f"sip:{code}", now=True)
    except Exception:
        logger.exception("Couldn't count a refused call")
    return _reject(f"{reason} (sent back to {supplier})", code)


def authorise(*, uuid, to, caller="", from_ip=""):
    """Decide one new call. Records it as active when allowed (until hang-up or its CDR)."""
    # Which number identifies the call: the dialled one, unless the call comes from an
    # origination IP marked "Caller's number (A-number)".
    from_ip = origin_ip(from_ip)
    origin = origin_for(from_ip)
    to = trunk_number(to, origin)
    number = match_origin(to, caller, origin)
    if not number:
        if origin and origin.account.voice_invalid_ivr and origin.account.active:
            d = _invalid_number(origin.account, to, uuid, from_ip)
            if d:
                return d
        if origin and origin.account.voice_onward and origin.account.active:
            return _carry_on(origin.account, to, uuid, from_ip, caller)
        return _send_back("Not one of our numbers", 404, to=to, from_ip=from_ip)
    with use_tenant(number.tenant_id):
        g = number.billing_group
        allowed_ips = list(OriginationIp.objects.filter(account_id=g.supplier_id).values_list("ip", flat=True))
        if allowed_ips and not ip_allowed(",".join(allowed_ips), from_ip):
            return _reject(f"Call from {from_ip or 'an unknown IP'}, not one of the supplier's origination IPs", 403)
        if over_cps(g.supplier):
            return _reject(f"{g.supplier} sent more than {g.supplier.voice_cps} new calls in one second", 503)
        if g.routing_type == BillingGroup.SMS:
            return _reject("This number's billing group is for SMS only", 403)
        if number.blocked or g.blocked or not g.active:
            return _reject("Number or billing group is blocked", 403)
        alloc = (Allocation.objects.select_related("client").filter(number=number, channel="voice",
                                                                    ends_at__isnull=True).first())
        max_seconds = (alloc.max_duration if alloc and alloc.max_duration else None) or g.max_duration or 0
        if number.ivr_id:
            # Our own phone menu answers it; the menu's choices decide where it goes next.
            return _admit_number(g, number, uuid, alloc.client if alloc else None,
                                 ivr=number.ivr_id, max_seconds=max_seconds)

        def undeliverable(reason, code):
            # Ours, but nowhere to send it. Sent back with the supplier's code if they asked for that.
            sup = g.supplier
            if sup.send_back_undeliverable:
                return _send_back(reason, code, to=to, from_ip=from_ip, supplier=sup, tenant_id=number.tenant_id)
            return _reject(reason, code)

        if not alloc:
            return undeliverable("Number isn't allocated to a client for calls", 404)
        configured = list(TerminationIp.objects.filter(account_id=alloc.client_id, trunk=alloc.trunk).order_by("priority", "pk"))
        if not configured:
            return undeliverable(f"{alloc.client} has no termination IP to send calls to on trunk {alloc.trunk or 'Main'}", 480)
        targets, bridge = trunk_route(number.number, configured, caller=caller, trunk=alloc.trunk)
        if not targets:
            return undeliverable(f"None of {alloc.client}'s termination IPs can be used here "
                                 "(not a valid address, or a TEST copy can't reach it)", 480)
        return _admit_number(g, number, uuid, alloc.client, targets=targets, trunk_bridge=bridge, trunk=alloc.trunk,
                             max_seconds=max_seconds)


def invalid_menu(tenant_id, country_iso2):
    """The phone menu that answers invalid numbers for this country in this portal: one picked for the
    country, else one with no countries picked (the menu for all others). None if neither exists."""
    from .models import Ivr
    menus = Ivr.unscoped.filter(tenant_id=tenant_id, for_invalid_numbers=True).order_by("pk")
    if country_iso2:
        menu = menus.filter(invalid_countries__iso2__iexact=country_iso2).first()
        if menu:
            return menu
    return menus.filter(invalid_countries__isnull=True).first()


def language_menu(tenant_id, dest, country_iso2=""):
    """The portal's ready-made "Please wait" menu in the language of the country dialled
    (voice/country_language.py), else its default "Please wait". None if the portal has neither."""
    from . import country_language
    from .library_setup import ensure_library
    from .models import Ivr
    key = (country_language.key_for_region(country_iso2) if country_iso2
           else country_language.key_for_number(dest))
    with use_tenant(tenant_id):
        ensure_library(tenant_id)
        menus = Ivr.objects.filter(library_key__in=[key, country_language.DEFAULT_KEY])
        found = {m.library_key: m for m in menus}
    return found.get(key) or found.get(country_language.DEFAULT_KEY)


def _invalid_priced(supplier, dest, country_iso2):
    """True when the Supplier's Calls rate card has a Money in rate for this invalid number's country."""
    if not country_iso2:
        return False
    from core.models import Country
    from inventory import ratecards
    country_id = Country.objects.filter(iso2__iexact=country_iso2).values_list("pk", flat=True).first()
    with use_tenant(supplier.tenant_id):
        return ratecards.price(supplier.pk, ratecards.IN, country_id, dest, channel=ratecards.VOICE) is not None


def _invalid_number(supplier, to, uuid, from_ip=""):
    """A Supplier's call to a number that isn't a real number, when they have "Connect calls to invalid
    numbers" on: the call is answered and hears the menu picked for that country, else the ready-made
    "Please wait" in the country's language, until the caller hangs up or the Supplier's limit for these calls.
    Jaden, 22 Dec 2026: Core makes its own internal test calls (billing reconciliation and route quality)
    only to invalid numbers, so these are connected and billed to the Supplier. None (go on as before) if
    the number is valid or the portal has no menu for it."""
    from . import validity
    dest = normalise(to)
    reason, country = validity.check(dest)
    if not reason:
        return None
    if not _invalid_priced(supplier, dest, country):
        # No Money in for it (country code that doesn't exist, or a country not on the Supplier's Calls rate
        # card): sent back with the Supplier's code, never answered for free and never carried on (#343).
        return _send_back(f"Invalid number ({reason}) with no Money in rate", 404, to=dest, from_ip=from_ip,
                          supplier=supplier, tenant_id=supplier.tenant_id)
    menu = invalid_menu(supplier.tenant_id, country) or language_menu(supplier.tenant_id, dest, country)
    if not menu:
        return None
    with use_tenant(supplier.tenant_id):
        if over_cps(supplier):
            return _reject(f"{supplier} sent more than {supplier.voice_cps} new calls in one second", 503)
        if supplier.voice_channels_in:
            # The message can run for minutes: it holds one of the Supplier's "Max calls at once".
            with transaction.atomic():
                refused = _reserve(supplier, uuid, None)
            if refused:
                return refused
    return Decision(True, reason=f"Invalid number ({reason}): answered by menu {menu}", number=dest, ivr=menu.pk,
                    supplier_id=supplier.pk, invalid=validity.KEY_FOR[reason],
                    max_seconds=supplier.voice_invalid_max_seconds or 0)


def _carry_on(supplier, to, uuid, from_ip, caller=""):
    """A call for a number that isn't ours, from a Supplier whose calls we carry on (voice/onward.py).
    Nowhere to send it: sent back with their code, like any other number that isn't ours."""
    from . import onward
    with use_tenant(supplier.tenant_id):
        if over_cps(supplier):
            return _reject(f"{supplier} sent more than {supplier.voice_cps} new calls in one second", 503)
        dest = normalise(to)
        p = onward.plan(supplier, dest, caller=caller)
        if not p.legs:
            return _send_back(f"Not one of our numbers, and not carried on: {p.reason}", 404, to=to,
                              from_ip=from_ip, supplier=supplier, tenant_id=supplier.tenant_id)
        return reserve_leg(supplier, uuid, dest, p.legs)


def _locked_accounts(ids):
    from crm.models import Account
    return {a.pk: a for a in Account.objects.select_for_update(no_key=True).filter(pk__in=ids).order_by("pk")}


def _full(client, uuid):
    return (client.voice_channels and
            ActiveCall.objects.filter(client=client, started_at__gte=stale_before()).exclude(uuid=uuid).count()
            >= client.voice_channels)


@transaction.atomic
def reserve_leg(supplier, uuid, dest, legs, previous=None):
    """Lock in the same order as number admission. Only book the next actual attempt."""
    decision = Decision(True, number=dest, legs=legs, supplier_id=supplier.pk)
    refused = _reserve(supplier, uuid, None, onward=decision, previous=previous)
    return refused if refused else decision


def _reserve_onward(supplier, uuid, decision, previous):
    legs = decision.legs
    accounts = _locked_accounts({supplier.pk, *(leg.client_id for leg in legs)})
    supplier = accounts.get(supplier.pk)
    if not supplier or not supplier.voice_onward:
        return _reject("Carry-on unavailable", 503)
    current = None
    if previous is not None:
        current = ActiveCall.objects.select_for_update().filter(
            uuid=uuid, supplier=supplier, client_id=previous, number=None).first()
        if not current:
            return _reject("Expired call attempt", 503)
    elif supplier.voice_channels_in and supplier_calls(supplier.pk).exclude(uuid=uuid).count() >= supplier.voice_channels_in:
        return _reject(f"{supplier} is at its limit of {supplier.voice_channels_in} calls at once", 503)
    for index, leg in enumerate(legs):
        client = accounts.get(leg.client_id)
        if not client or not client.active or not client.voice_termination or _full(client, uuid):
            continue
        if current:
            current.client = client
            current.save(update_fields=["client"])
        else:
            ActiveCall.objects.update_or_create(uuid=uuid, defaults=dict(
                number=None, billing_group=None, supplier=supplier, client=client, started_at=timezone.now()))
        decision.reason = f"Carried on to {client}"
        decision.legs = legs[index:]
        return None
    if current:
        current.delete()
        return Decision(False, return_last_bridge=True)
    return _reject("No Client has a free channel", 503)


def over_cps(supplier):
    """True if this new call takes the Supplier over their "Max new calls per second". Counted in the
    database, so every app process shares one count."""
    if not supplier or not supplier.voice_cps:
        return False
    import time
    from .models import CallSetupRate
    now = int(time.time())
    with transaction.atomic():
        row, _ = CallSetupRate.objects.select_for_update().get_or_create(account_id=supplier.pk)
        row.count = row.count + 1 if row.second == now else 1
        row.second = now
        row.save(update_fields=["count", "second"])
    return row.count > supplier.voice_cps


def supplier_calls(supplier_id):
    """Active calls across all inbound trunks and both routing paths in this portal."""
    return ActiveCall.objects.filter(supplier_id=supplier_id, started_at__gte=stale_before())


def _admit_number(g, number, uuid, client, **details):
    def allowed():
        return Decision(True, number=number.number, client=str(client) if client else "",
                        number_pk=number.pk, **details)

    # Keep the unlimited path free of writes and additional transactions.
    if not (g.restrict_overlapping or g.concurrent_limit or (client and client.voice_channels)
            or (g.supplier and g.supplier.voice_channels_in)):
        return allowed()
    with transaction.atomic():
        refused = _reserve(g.supplier, uuid, client.pk if client else None, g, number, client)
        return refused if refused else allowed()


def _reserve(supplier, uuid, client_id, g=None, number=None, client=None, *, onward=None, previous=None):
    """Caller holds the transaction through the final decision, so failed admission rolls back."""
    if onward is not None:
        return _reserve_onward(supplier, uuid, onward, previous)
    if g and (g.restrict_overlapping or g.concurrent_limit):
        g = BillingGroup.objects.select_for_update().get(pk=g.pk)
    channels = client.voice_channels if client else None
    # Lock dual-role accounts in a consistent order, including on reciprocal routes.
    ids = {supplier.pk} if supplier and supplier.voice_channels_in else set()
    if channels:
        ids.add(client_id)
    if ids:
        locked = _locked_accounts(ids)
        if channels:
            client = locked[client_id]
        if supplier and supplier.pk in locked:
            supplier = locked[supplier.pk]
    if supplier and supplier.voice_channels_in:
        limit = supplier.voice_channels_in
        if supplier_calls(supplier.pk).exclude(uuid=uuid).count() >= limit:
            return _reject(f"{supplier} is at its limit of {limit} calls at once", 503)
    live = ActiveCall.objects.filter(started_at__gte=stale_before())
    if g and g.restrict_overlapping and live.filter(number=number).exists():
        return _reject("This number is already on a call", 486)
    if g and g.concurrent_limit and live.filter(billing_group=g).count() >= g.concurrent_limit:
        return _reject(f"Range is at its limit of {g.concurrent_limit} calls at once", 503)
    if channels and _full(client, uuid):
        return _reject(f"{client} is at their limit of {client.voice_channels} calls at once", 503)
    ActiveCall.objects.update_or_create(uuid=uuid, defaults=dict(
        number=number, billing_group=g, supplier=supplier, client_id=client_id, started_at=timezone.now()))
    return None


def hangup(uuid):
    """The call ended: it no longer counts towards the limits."""
    ActiveCall.unscoped.filter(uuid=uuid).delete()
    ActiveCall.unscoped.filter(started_at__lt=stale_before()).delete()
