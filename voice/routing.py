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
* Phone menu (number): a number with a menu (IVR) is answered by it, client or not; the menu's
  choices decide where the call goes (voice/ivr.py). The range's limits still apply.
* Max duration (range or allocation): the switch hangs the call up when it is reached.
* Termination IPs (client): where we send the call, tried in their order (1 first). An address may
  carry a port (203.0.113.20:5080); anything that isn't a plain address or host name is skipped.
  Test and local copies only send calls to this machine and private addresses (core/environment.py).

Every one of these is optional: with nothing set, any call to a live, allocated number is taken.
"""
import logging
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

    @property
    def bridge(self):
        """FreeSWITCH bridge string: each target in order, `|` = try the next if one fails."""
        return "|".join(f"sofia/external/{self.number}@{t}" for t in self.targets)

    def as_dict(self):
        d = {"action": "allow" if self.allow else "reject", "reason": self.reason, "sip_code": self.sip_code}
        if self.allow:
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


def find_number(dialled):
    """Our Number for a dialled number: exact match first, then the longest number of ours that it
    starts with, in groups that allow partial matches."""
    dest = normalise(dialled)
    if not dest:
        return None
    exact = Number.unscoped.select_related("billing_group").filter(number=dest).first()  # global: numbers are unique
    if exact:
        return exact
    starts = [dest[:i] for i in range(len(dest) - 1, 5, -1)]
    hits = list(Number.unscoped.select_related("billing_group")
                .filter(number__in=starts, billing_group__allow_partial_match=True))
    return max(hits, key=lambda n: len(n.number)) if hits else None


def identify(dialled, caller="", from_ip=""):
    """The number a call is for. Calls from an origination IP marked "Caller's number (A-number)"
    are matched on the caller ID, all others on the number dialled."""
    # Platform level: an IP arrives before we know the portal. IPs are compared exactly.
    by_a = bool(from_ip) and OriginationIp.unscoped.filter(ip_type="A", ip=from_ip).exists()
    return find_number(caller if by_a else dialled)


def stale_before():
    return timezone.now() - timedelta(hours=getattr(settings, "VOICE_MAX_CALL_HOURS", 4))


def _reject(reason, code):
    return Decision(False, reason, code)


def _send_back(reason, default, *, to, from_ip, supplier=None, tenant_id=None):
    """Refuse with the supplier's send-back code and count it. The supplier is found by the origination
    IP the call came from when the number isn't ours; with none, the old default code is used."""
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
    number = identify(to, caller, from_ip)
    if not number:
        return _send_back("Not one of our numbers", 404, to=to, from_ip=from_ip)
    with use_tenant(number.tenant_id):
        g = number.billing_group
        allowed_ips = list(OriginationIp.objects.filter(account_id=g.supplier_id).values_list("ip", flat=True))
        if allowed_ips and not ip_allowed(",".join(allowed_ips), from_ip):
            return _reject(f"Call from {from_ip or 'an unknown IP'}, not one of the supplier's origination IPs", 403)
        if g.routing_type == BillingGroup.SMS:
            return _reject("This number's billing group is for SMS only", 403)
        if number.blocked or g.blocked or not g.active:
            return _reject("Number or billing group is blocked", 403)
        alloc = (Allocation.objects.select_related("client").filter(number=number, channel="voice",
                                                                    ends_at__isnull=True).first())
        max_seconds = (alloc.max_duration if alloc and alloc.max_duration else None) or g.max_duration or 0
        if number.ivr_id:
            # Our own phone menu answers it; the menu's choices decide where it goes next.
            refused = _limits(g, number, uuid)
            if refused:
                return refused
            return Decision(True, number=number.number, client=str(alloc.client) if alloc else "",
                            ivr=number.ivr_id, number_pk=number.pk, max_seconds=max_seconds)

        def undeliverable(reason, code):
            # Ours, but nowhere to send it. Sent back with the supplier's code if they asked for that.
            sup = g.supplier
            if sup.send_back_undeliverable:
                return _send_back(reason, code, to=to, from_ip=from_ip, supplier=sup, tenant_id=number.tenant_id)
            return _reject(reason, code)

        if not alloc:
            return undeliverable("Number isn't allocated to a client for calls", 404)
        configured = list(TerminationIp.objects.filter(account_id=alloc.client_id).order_by("priority", "pk")
                          .values_list("ip", flat=True))
        if not configured:
            return undeliverable(f"{alloc.client} has no termination IP to send calls to", 480)
        targets = usable_targets(configured)
        if not targets:
            return undeliverable(f"None of {alloc.client}'s termination IPs can be used here "
                                 "(not a valid address, or a TEST copy can't reach it)", 480)
        refused = _limits(g, number, uuid)
        if refused:
            return refused
        return Decision(True, number=number.number, client=str(alloc.client), targets=targets,
                        number_pk=number.pk, max_seconds=max_seconds)


def _limits(g, number, uuid):
    """The range's optional call limits. A refusal Decision, or None when the call may go ahead."""
    if not (g.restrict_overlapping or g.concurrent_limit):
        return None
    with transaction.atomic():
        # Lock the group so two calls at once can't both squeeze under the limit.
        g = BillingGroup.objects.select_for_update().get(pk=g.pk)
        live = ActiveCall.objects.filter(started_at__gte=stale_before())
        if g.restrict_overlapping and live.filter(number=number).exists():
            return _reject("This number is already on a call", 486)
        if g.concurrent_limit and live.filter(billing_group=g).count() >= g.concurrent_limit:
            return _reject(f"Range is at its limit of {g.concurrent_limit} calls at once", 503)
        ActiveCall.objects.update_or_create(uuid=uuid, defaults=dict(
            number=number, billing_group=g, started_at=timezone.now()))
    return None


def hangup(uuid):
    """The call ended: it no longer counts towards the limits."""
    ActiveCall.unscoped.filter(uuid=uuid).delete()
    ActiveCall.unscoped.filter(started_at__lt=stale_before()).delete()
