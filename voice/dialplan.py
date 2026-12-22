"""The voice switch's call setup, in FreeSWITCH's own language.

For every new call FreeSWITCH (mod_xml_curl) posts the call's details to /api/voice/dialplan/ and
expects a small XML "dialplan" back. We run the same rules as /api/voice/route/ (voice/routing.py)
and answer with one of:

* bridge: send the call to the client's termination IPs, one after another if one fails;
* respond: refuse the call with a real SIP code (404, 403, 486, 503 ...).

Anything that isn't a call setup question gets FreeSWITCH's "not found", and its own static
dialplan takes over (which refuses the call with 503). See deploy/freeswitch/conf/freeswitch.xml.
"""
import logging
from xml.sax.saxutils import quoteattr

from django.conf import settings
from django.db import InterfaceError, OperationalError

from core.codes import SIP

from .routing import Decision, authorise, trunk_route

logger = logging.getLogger(__name__)

NOT_FOUND = ('<document type="freeswitch/xml"><section name="result">'
             '<result status="not found"/></section></document>')

# Seconds we let a client's side ring before trying their next termination IP.
RING_TIMEOUT = 60

# Causes for our own refusals only. Never invent a cause for a remote answer.
REFUSAL_CAUSES = {403: 21, 404: 1, 480: 18, 486: 17, 503: 34}


def call_details(post):
    """The call setup question, from the fields FreeSWITCH posts (Hunt-* are the call as it is
    now; Caller-* the same at the start)."""
    def first(*keys):
        for k in keys:
            if post.get(k):
                return post[k].strip()
        return ""
    return dict(
        context=first("Hunt-Context", "Caller-Context"),
        uuid=first("Unique-ID", "Channel-Call-UUID", "variable_uuid")[:64],
        to=first("Hunt-Destination-Number", "Caller-Destination-Number", "variable_destination_number"),
        caller=first("Hunt-Caller-ID-Number", "Caller-Caller-ID-Number", "variable_caller_id_number"),
        from_ip=first("Hunt-Network-Addr", "Caller-Network-Addr", "variable_sip_network_ip"),
    )


def _safe(text, limit=200):
    """Text we put in the switch's dialplan. FreeSWITCH expands ${...} there, and ${api(...)} would
    run a command, so the characters that could start one never get through. The dialled number and
    caller come from whoever sends us the call, and names from portal users."""
    return "".join(ch for ch in str(text) if ch not in "${}\n\r")[:limit]


def _actions(*pairs):
    return "".join(f"<action application={quoteattr(app)} data={quoteattr(str(data))}/>" for app, data in pairs)


def document(context, actions):
    return ('<document type="freeswitch/xml"><section name="dialplan">'
            f'<context name={quoteattr(context)}><extension name="switch-route">'
            f'<condition field="destination_number" expression="^.*$">{actions}</condition>'
            '</extension></context></section></document>')


def _call_limit(d):
    ceiling = max(1, int(getattr(settings, "VOICE_MAX_CALL_HOURS", 4) * 3600))
    return min(int(d.max_seconds), ceiling) if d.max_seconds else ceiling


def _answer_timer(d):
    return ("set", f"execute_on_answer=sched_hangup +{_call_limit(d)} ALLOTTED_TIMEOUT")


def answer(post):
    """XML for one call setup request."""
    if post.get("section", "dialplan") != "dialplan":
        return NOT_FOUND
    q = call_details(post)
    if q["context"] == "ivr" and q["uuid"]:
        # A step inside one of our phone menus (voice/ivr.py).
        from . import ivr
        acts = ivr.step(q["to"], caller=q["caller"])
        return document("ivr", _actions(*acts)) if acts is not None else NOT_FOUND
    if q["context"] != "public" or not q["uuid"] or not q["to"]:
        return NOT_FOUND
    try:
        d = authorise(uuid=q["uuid"], to=q["to"], caller=q["caller"], from_ip=q["from_ip"])
    except (OperationalError, InterfaceError):
        # A restart can interrupt a query or leave a closed connection. Never retry
        # admission here: a reservation may already have committed.
        d = Decision(False, "Routing database unavailable", 503)
    if not d.allow:
        phrase = SIP.get(d.sip_code, ("",))[0]
        cause = REFUSAL_CAUSES.get(d.sip_code)
        reason = [("set", "disable_q850_reason=true"),
                  ("set", f"sip_rh_Reason=Q.850;cause={cause}")] if cause else []
        logger.info("Call %s to %s from %s refused: %s %s (%s)", q["uuid"], q["to"], q["from_ip"], d.sip_code,
                    phrase, d.reason)
        return document("public", _actions(
            ("log", _safe(f"NOTICE Refused {q['to']} from {q['from_ip']}: {d.sip_code} {phrase}: {d.reason}")),
            # Kept in the call record, so Call records shows the code even though no SIP answer came back.
            ("set", f"switch_sip_code={d.sip_code}"),
            ("set", f"switch_refused={_safe(d.reason)}"),
            *reason,
            ("respond", f"{d.sip_code} {phrase}".strip()),
        ))
    if d.invalid:
        # Not a real number: that country's menu answers it, then the call ends (voice/validity.py).
        from . import ivr
        return document("public", _actions(*ivr.invalid_actions(d.ivr, d.number, d.supplier_id, d.invalid, _call_limit(d))))
    if d.ivr:
        # The menu answers first. Its existing, possibly shorter timer survives transfer.
        from . import ivr
        return document("public", _actions(
            ("set", f"switch_route_number={d.number}"),
            # No silence timeout in an IVR (Jaden, 22 Dec 2026): a quiet caller stays on until they hang up.
            *ivr.entry_actions(d.ivr, d.number_pk, _call_limit(d))))
    if d.legs:
        return document("public", _actions(*carry_on_actions(d)))
    return document("public", _actions(
        ("set", f"switch_route_number={d.number}"),
        ("set", "continue_on_fail=false"),
        _answer_timer(d),
        ("set", "hangup_after_bridge=true"),
        ("set", f"call_timeout={RING_TIMEOUT}"),
        ("set", "inherit_codec=true"),
        # Late negotiation otherwise offers only the Supplier's codecs to the Client.
        ("export", "nolocal:absolute_codec_string=${ep_codec_string},${codecs}"),
        # Hang up a call whose audio has stopped for 5 minutes (30 if on hold): no billing a dead line.
        ("set", "media_timeout=300000"),
        ("set", "media_hold_timeout=1800000"),
        ("set", f"switch_trunk={d.trunk or 'Main'}"),
        ("bridge", d.bridge),
    ))


def carry_on_actions(d):
    """A call we carry on to Clients (voice/onward.py): one bridge per Client, cheapest first. When a
    Client fails in a way that means "try elsewhere" (onward.RETRY_CAUSES), the switch goes on to the next
    bridge; otherwise the call ends there with that Client's answer. switch_onward_client always names the
    Client being tried, so the call record shows the one that took the call (or the last one tried)."""
    from .onward import RETRY_CAUSES
    acts = [
        _answer_timer(d),
        ("set", f"switch_route_number={d.number}"),
        ("set", f"switch_onward_supplier={int(d.supplier_id)}"),
        ("set", "hangup_after_bridge=true"),
        ("set", f"continue_on_fail={RETRY_CAUSES}"),
        ("set", f"call_timeout={RING_TIMEOUT}"),
        ("set", "inherit_codec=true"),
        # Late negotiation otherwise offers only the Supplier's codecs to the Client.
        ("export", "nolocal:absolute_codec_string=${ep_codec_string},${codecs}"),
        ("set", "media_timeout=300000"),
        ("set", "media_hold_timeout=1800000"),
    ]
    for index, leg in enumerate(d.legs):
        trunk = getattr(leg, "trunk", "")
        acts.append(("set", f"switch_trunk={trunk or 'Main'}"))
        # Let the final bridge end the call with its own protocol cause, as
        # on a direct call. Only earlier Clients can fail over to another.
        if index == len(d.legs) - 1:
            acts.append(("set", "continue_on_fail=false"))
        acts.append(("set", f"switch_onward_client={int(leg.client_id)}"))
        acts.append(("bridge", leg.trunk_bridge or trunk_route(d.number, leg.targets, trunk=trunk)[1]))
    return acts
