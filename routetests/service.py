"""Route tests: start one, hand it to the process that owns the connection, and record what came back.

Who sends what (each test goes over the one connection picked, never a route plan or failover):
  * vendor-bind (outbound SMS client): the wholesale router sends a submit_sm on that bind and matches
    the client's delivery receipt back to the test (wholesale/router.py).
  * client-smsc (we bind to a client's server): the SMPP process sends it as submit_sm on that link
    (sms/client_push.py).
  * smpp-user (a client bound to us): the SMPP process sends it as deliver_sm on their bind
    (sms/smpp_server.py).
  * http-endpoint: the web app makes the HTTP request itself, straight away.
  * termination-ip (voice): the web app leaves a job file for the voice switch, which places the call
    (deploy/freeswitch/calltests.sh) and posts the call record (CDR) back like any other call.

Background processes call claim() and answered(); test keys there are strings "t<id>", so they can sit in
the same in-flight tables as real messages (whose ids are numbers) without being confused with them.
"""
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path

import requests
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import KINDS, SMS_IN, SMS_OUT, VOICE, RouteTest as T

logger = logging.getLogger(__name__)

# Not picked up after this long: the connection isn't up (or the process that sends it isn't running).
PICKUP_GRACE = timedelta(seconds=45)
# SMS sent but no answer after this long: no response.
ANSWER_GRACE = timedelta(seconds=60)
# Outbound SMS accepted but no receipt after this long: stop showing it as running. A receipt that
# arrives later is still recorded.
RECEIPT_WAIT = timedelta(minutes=30)
RING_SECONDS = 30
HOLD_CHOICES = [(5, "5 seconds"), (10, "10 seconds"), (30, "30 seconds"), (60, "1 minute")]
NUMBER_RE = re.compile(r"^\d{6,20}$")
CALLER_RE = re.compile(r"^\d{3,20}$")


def target_model(kind):
    from crm.models import ClientSmsc, HttpEndpoint, SmppUser, TerminationIp
    from wholesale.models import VendorBind
    return {"vendor-bind": VendorBind, "client-smsc": ClientSmsc, "smpp-user": SmppUser,
            "http-endpoint": HttpEndpoint, "termination-ip": TerminationIp}[kind]


def target_for(test):
    return target_model(test.kind).objects.filter(pk=test.target_id).first()


def testable(kind, target):
    """Why this connection can't be tested, or "" if it can."""
    from crm.models import SmppUser
    if kind == "smpp-user" and target.role != SmppUser.CLIENT:
        return ("Only a client's bind can be tested from here: we send them an SMS on it. Suppliers send "
                "traffic to us, so a test from their side has to start on their system.")
    if hasattr(target, "enabled") and not target.enabled:
        return "This connection is switched off. Switch it on first."
    return ""


def label(kind, target):
    if kind == "termination-ip":
        return f"{target.title} ({target.ip})"
    if kind == "http-endpoint":
        return f"{target.title} ({target.url})"[:200]
    return str(target)[:200]


DUPLICATE_SECONDS = 10


def start(user, kind, target, destination, source="", text="", hold_seconds=10, once=None):
    """Record and send one test, once (#325). A form posts a one-time token (`once`): posting the same form
    again, even much later, returns the first test, marked .duplicate = True, instead of sending again.
    Without a token, an identical test within DUPLICATE_SECONDS (a double click) is returned instead."""
    from django.db import transaction
    once = (once or "").strip()[:36] or None
    with transaction.atomic():
        # Requests for the same connection queue here, so the checks below see the first one.
        type(target).objects.select_for_update().filter(pk=target.pk).first()
        if once:
            same = T.objects.filter(request_token=once).first()
        else:
            # target_label carries the address (IP / URL), so a test to a changed address is never a duplicate.
            same = T.objects.filter(kind=kind, target_id=target.pk, target_label=label(kind, target),
                                    destination=destination, source=source, text=text, hold_seconds=hold_seconds,
                                    requested_by=user, request_token__isnull=True,
                                    created_at__gte=timezone.now() - timedelta(seconds=DUPLICATE_SECONDS)).first()
        if same:
            same.duplicate = True
            return same
        t = T.objects.create(account=target.account, kind=kind, target_id=target.pk, target_label=label(kind, target),
                             destination=destination, source=source, text=text, hold_seconds=hold_seconds,
                             requested_by=user, request_token=once)
    if kind == "http-endpoint":
        send_http(t, target)
    elif kind == "termination-ip":
        queue_call(t, target)
    t.duplicate = False
    return t


# ---------------------------------------------------------------- HTTP (right away)

def send_http(t, ep):
    from core.codes import from_exception
    from core.environment import customer_url_problem
    params = {ep.to_param: t.destination, ep.from_param: t.source, ep.message_param: t.text,
              ep.uuid_param: str(t.token)}
    t.sent_at = timezone.now()
    try:
        blocked = customer_url_problem(ep.url)  # #350: only public addresses on live
        if blocked:
            t.answer_code, t.answer_note = "net:blocked", blocked
            ok = False
        else:
            if ep.method == "GET":
                r = requests.get(ep.url, params=params, timeout=settings.FORWARD_TIMEOUT, allow_redirects=False)
            else:
                r = requests.post(ep.url, data=params, timeout=settings.FORWARD_TIMEOUT, allow_redirects=False)
            ok = 200 <= r.status_code < 300
            t.answer_code = f"http:{r.status_code}"
            t.answer_note = "" if ok else r.text[:300]
    except requests.RequestException as e:
        ok = False
        t.answer_code, t.answer_note = from_exception(e), f"{type(e).__name__}: {e}"[:300]
    t.answered_at = t.finished_at = timezone.now()
    t.state = T.DONE if ok else T.FAILED
    t.save()


# ---------------------------------------------------------------- SMS (background processes)

def claim(kind, target_id, limit=5):
    """Due tests for one connection, marked as sent. Returns [(key, source, destination, text)]."""
    now = timezone.now()
    out = []
    for pk in (T.unscoped.filter(kind=kind, target_id=target_id, state=T.QUEUED)
               .order_by("created_at").values_list("pk", flat=True)[:limit]):
        if T.unscoped.filter(pk=pk, state=T.QUEUED).update(state=T.SENT, sent_at=now):
            t = T.unscoped.get(pk=pk)
            out.append((f"t{pk}", t.source, t.destination, t.text))
    return out


def is_key(key):
    return isinstance(key, str) and key.startswith("t") and key[1:].isdigit()


def answered(key, ok, note="", code="", remote_id=""):
    """The other side answered (or didn't) a test SMS we sent."""
    from wholesale.pdu import id_alternative
    t = T.unscoped.filter(pk=int(key[1:])).first()
    if not t or t.state not in (T.QUEUED, T.SENT):
        return
    now = timezone.now()
    t.answered_at, t.answer_code, t.answer_note = now, code, (note or "")[:300]
    t.sent_at = t.sent_at or now
    if ok and t.channel == SMS_OUT:
        raw = (remote_id or "").strip().lower()
        t.state, t.remote_id, t.remote_id_alt = T.ANSWERED, raw[:65], id_alternative(raw)[:65]
    else:
        t.state, t.finished_at = (T.DONE if ok else T.FAILED), now
    t.save()


def failed(pk, code, note):
    """Couldn't send it at all (e.g. the bind is down)."""
    now = timezone.now()
    T.unscoped.filter(pk=pk, state__in=[T.QUEUED, T.SENT]).update(
        state=T.FAILED, answer_code=code, answer_note=note[:300], finished_at=now)


def due_outbound(limit=20):
    """Outbound SMS tests waiting for the wholesale router: [(pk, bind id, created at)]."""
    return list(T.unscoped.filter(kind="vendor-bind", state=T.QUEUED).order_by("created_at")
                .values_list("pk", "target_id", "created_at")[:limit])


def receipt(bind_id, rec):
    """A delivery receipt on an outbound client bind that matched no real message: is it a test's?"""
    from wholesale.pdu import FINAL_STATS, id_candidates
    ids = id_candidates(rec["id"])
    since = timezone.now() - timedelta(days=7)
    t = (T.unscoped.filter(kind="vendor-bind", target_id=bind_id, created_at__gte=since)
         .filter(Q(remote_id__in=ids) | Q(remote_id_alt__in=ids)).order_by("-created_at").first())
    if not t:
        return False
    t.receipt_raw = rec.get("raw", "")[:300]
    if rec["stat"] in FINAL_STATS and not t.receipt_stat:
        t.receipt_at = timezone.now()
        t.receipt_stat, t.receipt_err = rec["stat"], rec.get("err", "")[:10]
        t.network_error = rec.get("network_error", "")[:12]
        t.state, t.finished_at = T.DONE, t.receipt_at
    t.save()
    return True


# ---------------------------------------------------------------- calls (voice switch)

def call_dir():
    return Path(settings.CALLTEST_DIR)


def queue_call(t, tip):
    """Leave a job for the voice switch. It reads only these plain fields, and checks each again."""
    from voice.routing import usable_targets
    targets = usable_targets([tip.ip])
    if not targets:
        from core.environment import label as env_label
        t.state, t.finished_at, t.answer_code = T.FAILED, timezone.now(), "net:blocked"
        t.answer_note = (f"{env_label()} copy: test calls only go to this server and private addresses."
                         if not _is_production() else "That termination IP isn't a valid address to call.")
        t.save()
        return
    t.call_uuid = str(uuid.uuid4())
    t.save(update_fields=["call_uuid"])
    job = {"uuid": t.call_uuid, "number": t.destination, "caller": t.source, "target": targets[0],
           "ring": RING_SECONDS, "hold": t.hold_seconds}
    d = call_dir()
    for sub in ("jobs", "state"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    tmp = d / "jobs" / f".{t.token.hex}.tmp"
    tmp.write_text("".join(f"{k}={v}\n" for k, v in job.items()))
    os.replace(tmp, d / "jobs" / f"{t.token.hex}.job")


def _is_production():
    from core.environment import is_production
    return is_production()


def _call_state(t):
    p = call_dir() / "state" / f"{t.token.hex}.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _epoch(v):
    try:
        return datetime.fromtimestamp(int(v), tz=dt_tz.utc)
    except (TypeError, ValueError):
        return None


def take_cdr(data):
    """The voice switch's call record for a test call. Returns False if the call isn't a test."""
    t = T.unscoped.filter(call_uuid=data.get("uuid") or "-").first() if data.get("uuid") else None
    if not t:
        return False
    t.sent_at = data.get("start") or t.sent_at
    t.answered_at = data.get("answer") or t.answered_at
    t.cdr_at = timezone.now()
    for f in ("sip_code", "hangup_cause", "hangup_cause_q850", "pdd_ms", "duration", "billsec", "remote_media_ip"):
        if data.get(f) not in (None, ""):
            setattr(t, f, data[f])
    t.mos = data.get("mos_in")
    answered = bool(data.get("answer") or t.billsec)
    if not t.sip_code and answered:
        t.sip_code = 200
    t.answer_code = t.call_code
    t.state = T.DONE if answered or (t.sip_code and t.sip_code < 300) else T.FAILED
    t.finished_at = data.get("end") or timezone.now()
    t.save()
    return True


# ---------------------------------------------------------------- keeping the page up to date

def refresh(t):
    """Pick up the voice switch's progress and close tests that never got anywhere."""
    if not t.active:
        return t
    now = timezone.now()
    if t.is_call:
        st = _call_state(t)
        if st and t.state == T.QUEUED:
            t.state, t.sent_at = T.SENT, _epoch(st.get("started")) or now
        if st and st.get("state") == "done" and not t.cdr_at:
            result = (st.get("result") or "").strip()
            if result.startswith("+OK"):
                t.answered_at = t.answered_at or _epoch(st.get("ended")) or now
                t.answer_code = t.answer_code or "sip:200"
            elif result:
                from core.codes import Q850_BY_NAME, hangup_key
                cause = result.split()[-1].upper() if result.startswith("-ERR") else ""
                t.hangup_cause = cause[:40]
                t.hangup_cause_q850 = Q850_BY_NAME.get(cause)
                t.answer_code = hangup_key(cause) if cause else ""
                t.answer_note = result[:300]
            # The call record normally follows within seconds; don't wait for it forever.
            done_at = _epoch(st.get("ended")) or now
            if now - done_at > timedelta(seconds=t.hold_seconds + 30):
                t.state, t.finished_at = (T.DONE if result.startswith("+OK") else T.FAILED), now
        elif not st and t.state == T.QUEUED and now - t.created_at > PICKUP_GRACE:
            t.state, t.finished_at = T.FAILED, now
            t.answer_note = ("The voice switch didn't pick up the test call. It may not be running on this "
                             "server (Voice is set up on the server with docker compose).")
        elif t.state == T.SENT and now - (t.sent_at or t.created_at) > timedelta(
                seconds=RING_SECONDS + t.hold_seconds + 90):
            t.state, t.finished_at = T.FAILED, now
            t.answer_note = t.answer_note or "No result came back from the voice switch."
        t.save()
        return t
    if t.state == T.QUEUED and now - t.created_at > PICKUP_GRACE:
        failed(t.pk, "net:down", "Not sent: the connection wasn't up, so there was nothing to send it on. "
                                 "Check Bind status, or capture the bind to see why.")
    elif t.state == T.SENT and now - (t.sent_at or t.created_at) > ANSWER_GRACE:
        failed(t.pk, "net:noresp", "Sent, but no answer came back from their side in time.")
    elif t.state == T.ANSWERED and now - (t.answered_at or t.created_at) > RECEIPT_WAIT:
        T.unscoped.filter(pk=t.pk, state=T.ANSWERED).update(state=T.DONE, finished_at=now)
    t.refresh_from_db()
    return t


def defaults(kind, target):
    """Sensible starting values for the form, taken from real traffic where there is some."""
    from django.utils.timezone import now
    acc = target.account
    out = {"destination": "", "source": "", "text": f"Test {now():%H:%M} UTC", "hold_seconds": 10}
    if KINDS[kind][1] == SMS_IN:
        from inventory.models import Allocation
        from sms.models import Message
        a = (Allocation.objects.filter(client=acc, channel="sms", ends_at__isnull=True)
             .select_related("number").order_by("number__number").first())
        out["destination"] = a.number.number if a else ""
        last = Message.objects.filter(client=acc).exclude(source="").values_list("source", flat=True).first()
        out["source"] = last or "TEST"
    elif kind == "vendor-bind":
        from wholesale.models import OutboundMessage
        last = (OutboundMessage.objects.filter(vendor=acc, test=False).exclude(source="")
                .values_list("source", "destination").first())
        out["source"] = last[0] if last else "TEST"
    elif kind == "termination-ip":
        from inventory.models import Allocation
        from voice.models import Call
        a = (Allocation.objects.filter(client=acc, channel="voice", ends_at__isnull=True)
             .select_related("number").order_by("number__number").first())
        out["destination"] = a.number.number if a else ""
        out["source"] = Call.objects.filter(client=acc).exclude(caller_id="").values_list(
            "caller_id", flat=True).first() or ""
    return out


def buy_rate(target, destination):
    """Outbound SMS: what this client charges us for the destination, if we have their rate."""
    from wholesale import engine
    from wholesale.models import BuyRate
    country, network = engine.lookup(destination)
    if not country:
        return None, None
    return engine.rate_for(BuyRate, target.account_id, country, network), country


# What each kind sends, in the words the "Start a test" picker uses.
PICK_LABELS = {
    "vendor-bind": ("Test SMS", "our bind to them, for Outbound SMS"),
    "client-smsc": ("Test SMS", "we bind to their SMS server"),
    "smpp-user": ("Test SMS", "their SMPP bind to us"),
    "http-endpoint": ("Test SMS", "their web (HTTP) address"),
    "termination-ip": ("Test call", "their voice IP"),
}


def connections(kinds):
    """Every Client connection of these kinds, for the "Start a test" picker on /tests/.

    One entry per connection: {kind, id, account, label, what, off}. `off` says why it can't be tested
    right now (switched off), so the picker can show it greyed out instead of hiding it.
    Supplier logins are left out: they send traffic to us, so a test has to start on their system.
    """
    from crm.models import SmppUser
    out = []
    for kind in PICK_LABELS:
        if kind not in kinds:
            continue
        qs = target_model(kind).objects.select_related("account")
        if kind == "smpp-user":
            qs = qs.filter(role=SmppUser.CLIENT)
        for c in qs:
            what, how = PICK_LABELS[kind]
            down = " - not connected right now" if getattr(c, "bound", None) is False else ""
            out.append({"kind": kind, "id": c.pk, "account": c.account, "what": what,
                        "label": f"{what}: {c.title} ({how}){down}", "off": testable(kind, c)})
    out.sort(key=lambda c: (c["account"].title.lower(), c["what"], c["label"].lower()))
    return out
