"""Turn a raw CDR into a routed, billed Call."""
import math
from datetime import datetime, timezone as dt_tz
from decimal import Decimal

import logging

from django.db import transaction

from core.tenancy import use_tenant

from inventory.models import Allocation
from inventory.services import normalise
from .models import Call

logger = logging.getLogger(__name__)


def billable_seconds(billsec, first, nxt, minimum=0):
    """Billing increments like '60/60' or '1/1': the first block is charged in full, then
    each further block of `nxt` seconds. Unanswered calls bill 0."""
    if billsec <= 0:
        return 0
    first, nxt = max(first or 1, 1), max(nxt or 1, 1)
    secs = first if billsec <= first else first + math.ceil((billsec - first) / nxt) * nxt
    return max(secs, minimum or 0)


def _pick(rows, terms):
    if not rows:
        return None
    if terms:
        for r in rows:
            if r.payment_terms_id == terms.pk:
                return r
    return rows[0]


def _ts(v):
    """FreeSWITCH gives epoch microseconds (`*_uepoch`) or seconds (`*_epoch`)."""
    if v in (None, "", "0", 0):
        return None
    v = int(v)
    if v > 10**14:
        v = v / 1_000_000
    return datetime.fromtimestamp(v, tz=dt_tz.utc)


@transaction.atomic
def record_call(*, uuid, number_called, caller_id="", start=None, answer=None, end=None, duration=0, billsec=0,
                **extra):
    from .routing import match_origin, origin_for, trunk_number
    origin = origin_for(extra.get("from_ip"))
    dialled = number_called if extra.pop("route_already_matched", False) else trunk_number(number_called, origin)
    dest = normalise(dialled)
    extra.setdefault("raw_number_called", number_called or "")
    ivr_client = extra.pop("ivr_client", None)
    voicemail = extra.pop("voicemail", "")
    ivr_id = extra.pop("ivr_id", None)
    onward = (extra.pop("onward_supplier", None), extra.pop("onward_client", None))
    invalid = (extra.pop("invalid", "") or "", extra.pop("invalid_supplier", None))
    call = Call(uuid=uuid, number_called=dest, caller_id=caller_id[:64], start_stamp=start, answer_stamp=answer,
                end_stamp=end, duration=duration, billsec=billsec,
                **{k: v for k, v in extra.items() if v not in (None, "")})
    call._ivr = (ivr_id, ivr_client)
    call._voicemail = voicemail
    from .models import ActiveCall
    ActiveCall.unscoped.filter(uuid=uuid).delete()  # the call has ended
    if invalid[0] and invalid[1]:
        return _invalid(call, invalid[1], invalid[0], ivr_id)
    if onward[0]:
        return _carried_on(call, *onward)
    number = match_origin(dialled, caller_id, origin)
    if not number:
        return _sent_back(call, extra.get("from_ip") or "")
    with use_tenant(number.tenant_id):
        call = _bill(call, number, billsec)
        _voicemail(call, number)
        return call


def _invalid(call, supplier_id, reason_key, ivr_id):
    """A Supplier's call to an invalid number that a phone menu answered (voice/routing.py): their own test
    calls. Kept in their portal's Call records, marked Invalid, billed to them per second."""
    from core.models import Country
    from crm.models import Account
    from . import validity
    from .models import Ivr
    sup = Account.unscoped.filter(pk=supplier_id).first()
    if not sup:
        logger.warning("CDR %s names Supplier %s, which no longer exists", call.uuid, supplier_id)
        return call
    with use_tenant(sup.tenant_id):
        call.supplier = sup
        call.invalid_reason = validity.KEYS.get(reason_key, validity.NOT_A_NUMBER)
        call.service = "Invalid number"
        _reason, iso2 = validity.check(call.number_called)
        call.country = Country.objects.filter(iso2__iexact=iso2).first() if iso2 else None
        if ivr_id:
            call.ivr = Ivr.objects.filter(pk=ivr_id).first()
        # Answered and billed to the Supplier per second from their Calls rate card (Money in); no Client,
        # so no Money out. Tagged Invalid so it shows on its own line and can be checked against theirs.
        if call.country:
            from inventory import ratecards
            got = ratecards.price(sup.pk, ratecards.IN, call.country.pk, call.number_called, at=call.start_stamp,
                                  channel=ratecards.VOICE)
            if got:
                call.rate_in, call.currency = got
        call.client_seconds = 0
        call.billable_seconds = billable_seconds(call.billsec, 1, 1)
        call.due_in = (call.rate_in * Decimal(call.billable_seconds) / 60).quantize(Decimal("0.00001"))
        call.save()
    return call


def _carried_on(call, supplier_id, client_id):
    """A call to a number that isn't ours that we carried on to a Client (voice/onward.py). Priced from
    the Supplier's and the Client's Calls rate cards, rounded up by the Supplier's increment for calls we
    carry on. client_id is the Client the switch tried last: the one that took it, if anyone did."""
    from crm.models import Account
    from inventory import ratecards
    from wholesale.engine import lookup
    sup = Account.unscoped.filter(pk=supplier_id).first()
    if not sup:
        logger.warning("CDR %s names Supplier %s, which no longer exists", call.uuid, supplier_id)
        return call
    with use_tenant(sup.tenant_id):
        call.supplier = sup
        call.client = Account.objects.filter(pk=client_id).first() if client_id else None
        call.service = "Carried on"
        country, _network = lookup(call.number_called)
        call.country = country
        at = call.start_stamp
        if country:
            got = ratecards.price(sup.pk, ratecards.IN, country.pk, call.number_called, at=at, channel=ratecards.VOICE)
            if got:
                call.rate_in, call.currency = got
            if call.client:
                out = ratecards.price(call.client.pk, ratecards.OUT, country.pk, call.number_called, at=at,
                                      channel=ratecards.VOICE)
                if out and (not got or out[1] == call.currency):
                    call.rate_out = out[0]
        # Wholesale calls we carry on are billed per second on both sides. Increments are only ever chosen
        # on a billing group, for our own numbers (Jaden, 21 Dec 2026).
        call.billable_seconds = billable_seconds(call.billsec, 1, 1)
        call.due_in = (call.rate_in * Decimal(call.billable_seconds) / 60).quantize(Decimal("0.00001"))
        call.due_out = (call.rate_out * Decimal(call.billable_seconds) / 60).quantize(Decimal("0.00001"))
        call.save()
    return call


def _sent_back(call, from_ip):
    """A call to a number no portal has. If it came from a Supplier's origination IP and that Supplier keeps
    a record of what we send back, it is listed in their portal's Call records (no money). Otherwise
    there is nobody to show it to: it's only counted on the stats page."""
    from crm.models import OriginationIp
    from .routing import origin_ip
    from_ip = origin_ip(from_ip)
    o = OriginationIp.unscoped.select_related("account").filter(ip=from_ip).first() if from_ip else None
    if not o or not o.account.record_sent_back:
        logger.info("CDR %s to %s isn't one of our numbers; not kept", call.uuid, call.number_called)
        return call
    call.tenant_id, call.supplier = o.tenant_id, o.account
    call.save()
    return call


def _voicemail(call, number):
    """A voicemail left through a phone menu: listed on the Voicemail page."""
    from django.conf import settings
    from pathlib import Path
    from .models import Voicemail
    path = call._voicemail if hasattr(call, "_voicemail") else ""
    if not path or call.ivr_id is None:
        return
    p = Path(path)
    root = Path(settings.VOICE_MEDIA_DIR) / "voicemail"
    if p.parent != root or p.name != f"{call.uuid}.wav":
        logger.warning("Ignored voicemail path %s on call %s", path, call.uuid)
        return
    try:
        if p.stat().st_size <= 44:  # a WAV header and nothing else: they hung up before talking
            return
    except OSError:
        logger.warning("Voicemail file for call %s isn't there", call.uuid)
        return
    seconds = 0
    if call.end_stamp and call.answer_stamp:
        seconds = int((call.end_stamp - call.answer_stamp).total_seconds())
    Voicemail.objects.get_or_create(call_uuid=call.uuid, defaults=dict(
        number=number, ivr_id=call.ivr_id, caller_id=call.caller_id, file=str(p),
        created_at=call.end_stamp or call.start_stamp, seconds=seconds))


def _bill(call, number, billsec):
    if number:
        g = number.billing_group
        call.number, call.billing_group, call.supplier, call.currency = number, g, g.supplier, g.currency.code
        call.country_id = g.country_id
        alloc = (Allocation.objects.filter(number=number, channel="voice", ends_at__isnull=True)
                 .select_related("client", "payment_terms").first())
        if alloc and not number.blocked and g.routing_type in ("voice", "both"):
            call.client, call.service = alloc.client, alloc.service
        ivr_id, ivr_client = getattr(call, "_ivr", (None, None))
        if ivr_id:
            # Answered by one of our phone menus. The Client is whoever the pressed key sent the call to
            # (none if it never left the menu), and Money out counts only the time they had it.
            from crm.models import Account
            from .models import Ivr
            call.ivr = Ivr.objects.filter(pk=ivr_id).first()
            other = Account.objects.filter(pk=ivr_client).first() if ivr_client else None
            if other is None:
                call.client, call.service = None, ""
            elif not alloc or other.pk != alloc.client_id:
                call.client, call.service = other, ""
                alloc = None  # the number's allocation rate is for its own Client
            if call.client_seconds is None:
                call.client_seconds = billsec if call.client else 0
        terms = alloc.payment_terms if alloc else None
        gr = _pick(list(g.rates.filter(channel="voice")), terms)
        ar = _pick(list(alloc.rates.all()), terms) if alloc else None
        call.rate_in = gr.rate_in if gr else Decimal(0)
        call.rate_out = (ar.rate_out if ar else (gr.rate_out if gr else Decimal(0))) if call.client else Decimal(0)
        if not gr:
            # No per-minute rate on the billing group: use the agreed voice rate cards (the Supplier's for
            # money in, the Client's for money out), so a full-stream country is priced from the first call.
            from inventory import ratecards
            at = call.start_stamp
            card_in = ratecards.price(g.supplier_id, ratecards.IN, g.country_id, number.number, at=at,
                                      channel=ratecards.VOICE)
            if card_in:
                call.rate_in, call.currency = card_in
            if call.client and not ar:
                card_out = ratecards.price(call.client.pk, ratecards.OUT, g.country_id, number.number, at=at,
                                           channel=ratecards.VOICE)
                if card_out and (not card_in or card_out[1] == call.currency):
                    call.rate_out = card_out[0]
        if g.own_use:
            call.rate_out = Decimal(0)  # our own service: Money in from the Supplier, nobody to pay
        t = terms or (gr.payment_terms if gr else None)
        call.payment_terms = t.title if t else ""  # the short name, e.g. 30/45
        # The allocation's min/max duration (if set) overrides the billing group's.
        min_d = (alloc.min_duration if alloc and alloc.min_duration is not None else None) or g.min_duration
        max_d = (alloc.max_duration if alloc and alloc.max_duration else None) or g.max_duration
        call.billable_seconds = billable_seconds(billsec, g.billing_increment_first, g.billing_increment_next, min_d)
        if max_d:
            call.billable_seconds = min(call.billable_seconds, max_d)
        out_seconds = call.billable_seconds
        if call.client_seconds is not None:
            out_seconds = billable_seconds(call.client_seconds, g.billing_increment_first, g.billing_increment_next,
                                           min_d)
            if max_d:
                out_seconds = min(out_seconds, max_d)
        call.due_in = (call.rate_in * Decimal(call.billable_seconds) / 60).quantize(Decimal("0.00001"))
        call.due_out = (call.rate_out * Decimal(out_seconds) / 60).quantize(Decimal("0.00001"))
    call.save()
    return call


def refused_by_us(v):
    """Our own call setup refused the call. The dialplan marks its refusals with switch_refused; the bad
    call id and "app didn't answer" fallbacks only set switch_sip_code. A carried-on call that hands the
    Supplier its last Client's code (switch_onward_client set) is the Client's answer, not ours."""
    if v.get("switch_refused"):
        return True
    try:
        code = int(v.get("switch_sip_code"))
    except (TypeError, ValueError):
        return False
    return 100 <= code <= 699 and not v.get("switch_onward_client")


def from_freeswitch_json(cdr: dict):
    """Map a FreeSWITCH mod_json_cdr document to record_call() arguments."""
    from .routing import origin_ip
    if not isinstance(cdr, dict) or not isinstance(cdr.get("variables", {}), dict):
        raise ValueError("expected a CDR object with a variables object")
    v = cdr.get("variables", {})
    cf = (cdr.get("callflow") or [{}])
    cf = cf[0] if isinstance(cf, list) else cf
    if not isinstance(cf, dict) or not isinstance(cf.get("caller_profile", {}), dict):
        raise ValueError("invalid callflow or caller profile")
    profile = cf.get("caller_profile", {})

    def i(x):
        try:
            return int(x)
        except (TypeError, ValueError):
            return None

    mos = v.get("rtp_audio_in_mos")
    # The final SIP answer: sip_term_status is set when the far side ended it with a SIP response;
    # otherwise read it from "sip:503" in the protocol-specific causes (this leg, then the bridged one).
    # switch_sip_code: the code our own call setup refused the call with (voice/dialplan.py).
    sip = i(v.get("switch_sip_code")) or i(v.get("sip_term_status"))
    if sip is None:
        from core.codes import sip_from_cause
        sip = (sip_from_cause(v.get("proto_specific_hangup_cause"))
               or sip_from_cause(v.get("last_bridge_proto_specific_hangup_cause")))
    if sip is None and i(v.get("billsec")):
        sip = 200
    # Phone menus: when the call was passed on to a Client (bridge time), so they're paid only from then.
    client_seconds = None
    if v.get("switch_ivr"):
        bridged = _ts(v.get("bridge_uepoch") or v.get("bridge_epoch"))
        ended = _ts(v.get("end_uepoch") or v.get("end_epoch"))
        if v.get("switch_ivr_client") and bridged and ended:
            client_seconds = max(0, round((ended - bridged).total_seconds()))
        elif not v.get("switch_ivr_client"):
            client_seconds = 0
    return dict(
        uuid=v.get("uuid") or cdr.get("core-uuid", ""),
        # A phone menu moves the call between its own steps ("menu_1_3", "ivr_1_3_9"), which become the
        # call's destination_number; keep the original input separate from the matched number.
        route_already_matched=bool(v.get("switch_ivr") and v.get("switch_route_number")),
        raw_number_called=((v.get("switch_ivr") and (v.get("switch_raw_number") or profile.get("destination_number")))
                           or v.get("destination_number") or profile.get("destination_number") or ""),
        number_called=((v.get("switch_ivr") and v.get("switch_route_number")) or v.get("destination_number")
                       or profile.get("destination_number", "")),
        caller_id=v.get("caller_id_number") or profile.get("caller_id_number", ""),
        cnam=v.get("caller_id_name") or profile.get("caller_id_name", ""),
        start=_ts(v.get("start_uepoch") or v.get("start_epoch")),
        answer=_ts(v.get("answer_uepoch") or v.get("answer_epoch")),
        end=_ts(v.get("end_uepoch") or v.get("end_epoch")),
        duration=i(v.get("duration")) or 0,
        billsec=i(v.get("billsec")) or 0,
        pdd_ms=i(v.get("progress_mediamsec")),
        from_ip=origin_ip(v.get("sip_network_ip", "")),
        remote_media_ip=v.get("remote_media_ip", ""),
        hangup_cause=v.get("hangup_cause", ""),
        hangup_cause_q850=i(v.get("hangup_cause_q850")),
        proto_specific_cause=v.get("proto_specific_hangup_cause", ""),
        sip_hangup_disposition=v.get("sip_hangup_disposition", ""),
        sip_code=sip if sip is not None and 100 <= sip <= 699 else None,
        refused_by_us=refused_by_us(v),
        mos_in=Decimal(mos) if mos else None,
        ivr_id=i(v.get("switch_ivr")),
        ivr_key=(v.get("switch_ivr_key") or "")[:4],
        ivr_client=i(v.get("switch_ivr_client")),
        client_seconds=client_seconds,
        voicemail=v.get("switch_voicemail", ""),
        onward_supplier=i(v.get("switch_onward_supplier")),
        onward_client=i(v.get("switch_onward_client")),
        invalid=str(v.get("switch_invalid") or "")[:20],
        invalid_supplier=i(v.get("switch_invalid_supplier")),
        trunk=str(v.get("switch_trunk") or "")[:48],
    )
