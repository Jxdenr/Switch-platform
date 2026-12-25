"""Built-in SMPP 3.4 server. Everyone who binds TO us connects here.

* Suppliers bind (transmitter or transceiver) and send SMS for our numbers with submit_sm.
  Each one is recorded and routed exactly like SMS that arrive any other way.
* Clients bind (receiver or transceiver) and receive the SMS for their allocated numbers as
  deliver_sm. Delivery is retried with the same back-off as HTTP forwarding.

Binds where WE connect out to a carrier's SMSC still go through Jasmin (see sync_jasmin). Binds we
make to a client's own server, to hand them their SMS, run in this process (see client_push.py).
Run with `manage.py smpp_server`. Bind status shown in the app is kept up to date from here.

* Wholesale customers bind (any mode) and send traffic to be routed to vendors. Their submit_sm
  is answered with our message ID; the vendor's real receipt comes back to them as deliver_sm
  (see wholesale/). Each bind has a messages-per-second limit; over it they get ESME_RTHROTTLED.

Long messages sent in parts (UDH or sar_ TLVs) are stored one record per part (billed per part) and
passed on to the client as one message once every part is in (sms/parts.py).
"""
import hmac
import asyncio
import logging
import string
import struct
import unicodedata
from time import monotonic as _monotonic

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from core.codes import smpp_key
from sms import gsm7, refusals

logger = logging.getLogger("smpp")

BIND_RX, BIND_TX, BIND_TRX = 0x01, 0x02, 0x09
BIND_NAMES = {BIND_RX: "receiver", BIND_TX: "transmitter", BIND_TRX: "transceiver"}
SUBMIT_SM, DELIVER_SM, UNBIND, ENQUIRE_LINK, GENERIC_NACK = 0x04, 0x05, 0x06, 0x15, 0x80000000
QUERY_SM, REPLACE_SM, CANCEL_SM, DATA_SM, SUBMIT_MULTI = 0x03, 0x07, 0x08, 0x103, 0x21
RCANCELFAIL, RREPLACEFAIL, RQUERYFAIL = 0x11, 0x13, 0x67
RESP = 0x80000000
ROK, RINVCMDID, RALYBND, RINVBNDSTS, RSYSERR, RBINDFAIL, RINVPASWD, RINVSYSID, RSUBMITFAIL = (
    0x00, 0x03, 0x05, 0x04, 0x08, 0x0D, 0x0E, 0x0F, 0x45)
RTHROTTLED = 0x58
# Text we pass on to clients as plain data_coding 0. Kept to characters that read the same whether a
# client decodes 0 as GSM or as ASCII; anything else goes as Unicode, which every client reads the same.
GSM_SAFE = set(string.ascii_letters + string.digits + " \r\n!\"#%&'()*+,-./:;<=>?")
DELIVERY_TIMEOUT = 30  # seconds to wait for deliver_sm_resp
# A partner that stops reading (their side hung, or a dead network path) fills the connection's buffer, and
# writing to it then waits forever. That used to freeze deliveries to EVERY partner in this process, so a
# write that can't go out in SEND_TIMEOUT closes that one connection instead.
SEND_TIMEOUT = 10
DELIVER_ROUND_TIMEOUT = 20  # one partner's delivery round can't hold up the others longer than this
WINDOW = 100  # deliver_sm (SMS, receipts, replies) sent to one partner before we wait for their answers
LATE_ANSWER_SECONDS = 300  # still accept an answer this long after giving up on it
SHARE_SECONDS = 5  # how often each process re-reads how many connections a login has in all processes


def cstr(data, pos):
    end = data.index(b"\0", pos)
    return data[pos:end].decode("latin-1"), end + 1


def pdu(command_id, status, seq, body=b""):
    return struct.pack(">IIII", 16 + len(body), command_id, status, seq) + body


def alphabet(data_coding):
    """"gsm", "ucs2" or "8bit" for a data_coding value. 0x00-0x0F are SMPP's own values; above that
    the GSM 03.38 coding groups apply, e.g. 0x18 is UCS-2 shown as a flash message, 0xF0 GSM class 0."""
    dc = data_coding or 0
    if dc < 0x10:
        return {0: "gsm", 8: "ucs2"}.get(dc, "8bit")
    if dc < 0x80:  # general data coding groups: bits 3-2 give the alphabet
        return ("gsm", "8bit", "ucs2", "8bit")[(dc >> 2) & 3]
    if 0xE0 <= dc <= 0xEF:
        return "ucs2"
    if dc >= 0xF0:
        return "8bit" if dc & 0x04 else "gsm"
    return "gsm"


def decode_text(raw, data_coding, esm_class):
    if esm_class & 0x40 and raw:  # strip user data header (concatenated SMS)
        raw = raw[raw[0] + 1:]
    kind = alphabet(data_coding)
    if kind == "ucs2" and mislabelled_utf8(raw):
        text = raw.decode("utf-8")
    elif kind == "ucs2":
        text = raw.decode("utf-16-be", "replace")
    elif kind == "gsm":
        text = gsm7.decode_default(raw)  # standard SMS alphabet, or ASCII from senders who use that
    else:
        text = raw.decode("latin-1")  # 1 (ASCII), 3 (Latin-1) and anything else 8-bit
    # The database can't store NUL; binary or mislabelled messages used to fail with 0x08.
    return text.replace("\0", "")


def mislabelled_utf8(raw):
    """Some senders mark UTF-8 text as data_coding 8 (UCS-2). Read as UCS-2 it turns into Chinese-looking
    characters and replacement marks, e.g. Arabic UTF-8 (D8 xx D9 xx) lands on UTF-16 surrogates.
    Real UCS-2 text almost never is valid UTF-8 with non-ASCII characters and no control bytes: Latin
    text in UCS-2 is full of 0x00 bytes, and other scripts break UTF-8's strict byte patterns."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if any(ord(c) < 0x20 and c not in "\r\n\t" for c in text):
        return False  # Latin text in real UCS-2 has 0x00 bytes
    if len(raw) % 2:
        return True  # UCS-2 is two bytes per character, so an odd length can't be UCS-2
    if all(ord(c) < 0x80 for c in text):
        # Plain ASCII bytes. Short ones can be real Chinese/Japanese in UCS-2 (e.g. 4E2D); a longer
        # run of ordinary words with spaces is English or similar sent with the wrong label.
        return len(raw) >= 12 and " " in text
    try:
        ucs2 = raw.decode("utf-16-be")
    except UnicodeDecodeError:
        return True  # unpaired surrogates: not valid UCS-2/UTF-16
    # Both readings are valid: trust UTF-8 only if every character is a letter, digit, space or
    # ordinary punctuation, which mislabelled text is and random UCS-2 bytes read as UTF-8 aren't.
    import unicodedata
    ok = sum(unicodedata.category(c)[0] in "LMNPZS" or c in "\r\n\t" for c in text)
    return ok == len(text) and not all(unicodedata.category(c)[0] in "L" for c in ucs2)


def encode_text(text):
    if all(c in GSM_SAFE for c in text):
        return 0, text.encode("ascii")
    return 8, text.encode("utf-16-be")


def parse_submit(body):
    pos = 0
    _service, pos = cstr(body, pos)
    src_ton, src_npi = body[pos], body[pos + 1]
    src, pos = cstr(body, pos + 2)
    dst_ton, dst_npi = body[pos], body[pos + 1]
    dst, pos = cstr(body, pos + 2)
    esm_class, _proto, _prio = body[pos], body[pos + 1], body[pos + 2]
    _sched, pos = cstr(body, pos + 3)
    _valid, pos = cstr(body, pos)
    registered, _replace, coding, _default_id, sm_len = body[pos:pos + 5]
    pos += 5
    sm = body[pos:pos + sm_len]
    pos += sm_len
    while pos + 4 <= len(body):  # optional TLVs: use message_payload when short_message is empty
        tag, length = struct.unpack(">HH", body[pos:pos + 4])
        if tag == 0x0424 and not sm:
            sm = body[pos + 4:pos + 4 + length]
        pos += 4 + length
    from wholesale.pdu import parse_submit_raw
    try:
        raw = parse_submit_raw(body)  # which part of a long SMS this is (UDH or sar_ TLVs), if any
        part = dict(part_ref=raw["part_ref"], part_num=raw["part_num"], part_total=raw["part_total"])
    except (ValueError, IndexError):
        part = {}
    return dict(source=src, destination=dst, body=decode_text(sm, coding, esm_class), source_ton=src_ton,
                source_npi=src_npi, dest_ton=dst_ton, dest_npi=dst_npi, registered_delivery=bool(registered & 1),
                **part)


def client_parts(text, ref=1):
    """One SMS for a Client as the PDUs it goes in: [(data_coding, esm_class, short_message)].

    Up to 160 GSM / 70 UCS-2 characters: one PDU. Longer: concatenated parts with a user data header
    (153 / 67 characters each), the way phones and every SMSC send long SMS. We used to send long text
    as one oversized short_message or a message_payload TLV, which many platforms refuse or cut off."""
    coding, payload = encode_text(text)
    single, size = (160, 153) if coding == 0 else (140, 134)
    if len(payload) <= single:
        return [(coding, 0, payload)]
    chunks, i = [], 0
    while i < len(payload):
        end = min(i + size, len(payload))
        if coding == 8 and end < len(payload) and 0xD8 <= payload[end - 2] <= 0xDB:
            end -= 2  # never cut an emoji (a UTF-16 surrogate pair) in half
        chunks.append(payload[i:end])
        i = end
    chunks = chunks[:255]
    ref &= 0xFF
    return [(coding, 0x40, bytes([5, 0, 3, ref, len(chunks), n + 1]) + c) for n, c in enumerate(chunks)]


def ascii_sender(source):
    """A sender written only in digits (any script: Arabic-Indic, full-width...) as ASCII digits, so it
    goes out as a real number instead of '????' (#379). Any other sender is returned as it is, minus '+'."""
    s = (source or "").lstrip("+")
    if s and all(ch.isdecimal() for ch in s):
        return "".join(str(unicodedata.decimal(ch)) for ch in s)
    return s


def message_head(source, destination, coding, esm_class, src_ton_npi=None):
    s = ascii_sender(source)
    src_ton, src_npi = src_ton_npi or ((1, 1) if s.isdigit() else (5, 0))
    return (b"\0" + bytes([src_ton, src_npi]) + s.encode("latin-1", "replace")[:20] + b"\0"
            + bytes([1, 1]) + destination.lstrip("+").encode()[:20] + b"\0" + bytes([esm_class, 0, 0]) + b"\0\0"
            + bytes([0, 0, coding, 0]))


def build_delivers(source, destination, text, ref=1):
    """deliver_sm bodies for one SMS to a Client's bind: one, or one per part of a long SMS."""
    return [message_head(source, destination, coding, esm) + bytes([len(sm)]) + sm
            for coding, esm, sm in client_parts(text, ref)]


def build_deliver(source, destination, text):
    return build_delivers(source, destination, text)[0]


class PartTracker:
    """A long SMS goes to a Client as several PDUs. Its result is reported once: failed (or "slow down") at
    the first part they don't take, delivered once they took every part."""

    def __init__(self):
        self.open = {}  # message key -> [answers still to come, already reported]

    def sent(self, key, parts):
        self.open[key] = [parts, False]

    def answer(self, key, outcome):
        """outcome "ok", "slow" or "fail". Returns the outcome to report now, or None."""
        e = self.open.get(key)
        if e is None:
            return outcome
        e[0] -= 1
        report = None
        if outcome != "ok" and not e[1]:
            e[1], report = True, outcome
        elif outcome == "ok" and e[0] <= 0 and not e[1]:
            report = "ok"
        if e[0] <= 0:
            del self.open[key]
        return report


def data_sm_as_submit(body):
    """A data_sm turned into the submit_sm it stands for (same addresses, coding and TLVs; the text is in
    message_payload). Some carriers send with data_sm instead of submit_sm."""
    pos = 0
    _service, pos = cstr(body, pos)
    src_start = pos
    _src, pos = cstr(body, pos + 2)
    _dst, pos = cstr(body, pos + 2)
    addresses = body[src_start:pos]
    esm_class, registered, coding = body[pos], body[pos + 1], body[pos + 2]
    tlvs = body[pos + 3:]
    return (b"\0" + addresses + bytes([esm_class, 0, 0]) + b"\0\0" + bytes([registered, 0, coding, 0, 0]) + tlvs)


def smpp_time(when):
    """SMPP absolute time (YYMMDDhhmmsstnnp), in UTC."""
    if not when:
        return ""
    from datetime import timezone as _tz
    return when.astimezone(_tz.utc).strftime("%y%m%d%H%M%S") + "000+"


def query_answer(message_id, final, state, error=0):
    """query_sm_resp body: message_id, final_date (blank while not final), message_state, error_code."""
    return message_id.encode()[:64] + b"\0" + (final.encode() if final else b"") + b"\0" + bytes([state, error])


# ---- database helpers (run in a worker thread) ----

def _retry(fn):
    """Retry a DB write briefly if the database is momentarily locked."""
    import functools
    import time as _t

    from django.db import OperationalError, connection

    @functools.wraps(fn)
    def wrapper(*a, **k):
        for attempt in range(5):
            try:
                return fn(*a, **k)
            except OperationalError:
                if connection.in_atomic_block or attempt == 4:
                    raise
                connection.close()
                _t.sleep(0.05 * (attempt + 1))
    return wrapper


# Why a bind was refused, in words, for the platform admin's Errors page.
REFUSALS = {RINVSYSID: "unknown or disabled username", RINVPASWD: "wrong password",
            RBINDFAIL: "their IP isn't on the allowed list, or a client tried to bind as transmitter only"}


@sync_to_async
def authenticate(system_id, password, ip):
    from crm.models import SmppUser
    u = SmppUser.objects.select_related("account").filter(username=system_id).first()
    if not u:
        return None, RINVSYSID
    if not u.enabled:
        refused(u, "This login is disabled in the portal.", ip, RINVSYSID)
        return None, RINVSYSID
    if not hmac.compare_digest(u.password.encode(), (password or "").encode()):
        refused(u, "Wrong password.", ip, RINVPASWD)
        return None, RINVPASWD
    from core.iplock import ip_allowed
    if not ip_allowed(u.ip, ip):
        refused(u, f"Connected from {ip}, which isn't on this login's allowed IP list.", ip, RBINDFAIL)
        return None, RBINDFAIL
    return u, ROK


def refused(user, reason, ip, status=None):
    """Record a refused login, with the SMPP code we answered (bind_resp command_status)."""
    from monitor.events import record
    record("smpp_user", user, "refused", reason, ip, code=smpp_key(status) if status is not None else "")


@sync_to_async
def refused_async(user, reason, ip, status=None):
    refused(user, reason, ip, status)


@sync_to_async
@_retry
def set_bound(user_id, bound, reason="", ip=""):
    from crm.models import SmppUser
    from crm.notify import bind_changed
    from monitor.events import changed
    u = changed("smpp_user", SmppUser, user_id, bound, reason, ip)
    if u:
        bind_changed(u.account, u, bound)


@sync_to_async
@_retry
def session_opened(user_id, reason="", ip=""):
    """One more connection for this login, in any SMPP process: it's bound."""
    _count_session(user_id, +1, reason, ip)


@sync_to_async
@_retry
def session_closed(user_id, reason="", ip=""):
    """One connection fewer. The login shows as down only once its last connection, in every SMPP
    process, has closed (several processes share port 2775, see SMPP_WORKERS)."""
    _count_session(user_id, -1, reason, ip)


def _count_session(user_id, step, reason, ip):
    from django.db import transaction
    from crm.models import SmppUser
    from crm.notify import bind_changed
    from monitor.events import changed
    with transaction.atomic():
        row = SmppUser.objects.select_for_update().filter(pk=user_id).values("open_sessions").first()
        if row is None:
            return
        n = max(0, row["open_sessions"] + step)
        u = changed("smpp_user", SmppUser, user_id, n > 0, reason, ip, open_sessions=n)
    if u:
        bind_changed(u.account, u, n > 0)


@sync_to_async
def open_sessions(user_ids):
    from crm.models import SmppUser
    return dict(SmppUser.objects.filter(pk__in=user_ids).values_list("pk", "open_sessions"))


@sync_to_async
def store_submit(username, fields):
    """Returns (command_status for submit_sm_resp, our message id or "")."""
    from .routing import receive
    msg = receive(smpp_username=username, channel="smpp", **fields)
    status = int(msg.supplier_code.partition(":")[2], 16)
    return status, (str(msg.uuid) if status == ROK else "")


@sync_to_async
def split_submit(user_id, body):
    """Returns (command_status, our message id or ""). Our numbers or wholesale, by the number (sms/streams.py)."""
    from . import streams
    return streams.smpp_submit(user_id, body)


@sync_to_async
def flush_refusals():
    refusals.flush()


@sync_to_async
def wholesale_submit(user_id, body):
    """Returns (command_status, our message id or "")."""
    from crm.models import SmppUser
    from wholesale import engine, pdu as wpdu
    u = SmppUser.objects.select_related("account", "wholesale").get(pk=user_id)
    try:
        fields = wpdu.parse_submit_raw(body)
    except (ValueError, IndexError):
        return RSYSERR, ""
    res = engine.accept(u.account, fields, smpp_user=u)
    if res.status == ROK and res.message.test:
        engine.simulate_test(res.message)
    return res.status, (res.message.message_id if res.status == ROK else "")


@sync_to_async
def wholesale_settings(user_id):
    from wholesale.models import SmppTestSettings
    return SmppTestSettings.objects.get_or_create(smpp_user_id=user_id)[0].tps


@sync_to_async
@_retry
def wholesale_dlrs(account_id, limit=50):
    from wholesale import engine, pdu as wpdu
    return [(m.pk, wpdu.build_receipt(m.source, m.destination, m.message_id, m.stat, m.err, m.created_at,
                                      m.done_at, m.body, m.network_error))
            for m in engine.due_dlrs(account_id, limit=limit)]


@sync_to_async
@_retry
def wholesale_dlr_result(msg_pk, ok, error="", code=""):
    from wholesale import engine
    engine.dlr_result(msg_pk, ok, error, code)


@sync_to_async
@_retry
def wholesale_replies(account_id, limit=50):
    from wholesale import engine, pdu as wpdu
    return [(r.pk, wpdu.build_mo(r.source, r.destination, r.esm_class, r.data_coding, bytes(r.payload)))
            for r in engine.due_replies(account_id, limit=limit)]


@sync_to_async
@_retry
def wholesale_reply_result(reply_pk, ok, error="", code=""):
    from wholesale import engine
    engine.reply_result(reply_pk, ok, error, code)


@sync_to_async
@_retry
def due_for(user_id, exclude, limit=50):
    from datetime import timedelta
    from routetests.service import claim
    from .models import Message
    now = timezone.now()
    # Other workers cannot see this session's in-flight window. Keep a received
    # row leased through the response timeout plus a drain and polling margin.
    # Failed rows already wait longer via sms_ready's retry backoff.
    cutoff = now - timedelta(seconds=DELIVERY_TIMEOUT + SEND_TIMEOUT + 5)
    available = (Q(status=Message.FAILED) |
                 Q(status=Message.RECEIVED, last_attempt_at__isnull=True) |
                 Q(status=Message.RECEIVED, last_attempt_at__lte=cutoff))
    # Route tests ("Send test SMS" on this client's bind) go first; their keys are "t<id>" strings.
    out = claim("smpp-user", user_id)
    exclude = [e for e in exclude if isinstance(e, int)]
    from .parts import deliverable, sms_ready
    qs = (Message.objects.filter(client_bind_id=user_id, http_endpoint__isnull=True,
                                 forward_attempts__lt=settings.FORWARD_MAX_ATTEMPTS)
          .filter(available).filter(deliverable(now)).exclude(pk__in=exclude)
          .filter(sms_ready(now)).order_by("received_at")[:limit])
    for m in qs:
        # Claim it only if no other SMPP process took it since we read it (same attempts count).
        if not Message.objects.filter(available, pk=m.pk, status=m.status, last_attempt_at=m.last_attempt_at,
                                      forward_attempts=m.forward_attempts).update(
                forward_attempts=m.forward_attempts + 1, last_attempt_at=now):
            continue
        out.append((m.pk, m.source, m.destination, m.body))
    return out


@sync_to_async
def query_state(user_id, message_id):
    """(command_status, query_sm_resp body) for a query_sm: what happened to one SMS this login sent us."""
    from crm.models import SmppUser
    from wholesale.pdu import STAT_TO_STATE
    u = SmppUser.objects.select_related("account").filter(pk=user_id).first()
    if not u or not message_id:
        return RQUERYFAIL, b""
    from wholesale.models import OutboundMessage as O
    # One bind carries both streams (sms/streams.py): a wholesale message id, else one of our numbers' records.
    m = O.unscoped.filter(customer_id=u.account_id, message_id=message_id).first() if u.role in (
        u.WHOLESALE, u.SUPPLIER) else None
    if m:
        if m.status in O.FINAL:
            stat = m.stat or {O.DELIVERED: "DELIVRD", O.EXPIRED: "EXPIRED", O.REJECTED: "REJECTD"}.get(m.status, "UNDELIV")
            return ROK, query_answer(message_id, smpp_time(m.done_at or m.dlr_received_at or m.created_at),
                                     STAT_TO_STATE.get(stat, 7))
        if m.status == O.REFUSED:
            return ROK, query_answer(message_id, smpp_time(m.created_at), 8)
        return ROK, query_answer(message_id, "", 1)
    from .models import Message
    from .receipts import final_q
    import uuid as _uuid
    try:
        key = _uuid.UUID(message_id)
    except ValueError:
        return RQUERYFAIL, b""
    m = Message.unscoped.filter(uuid=key, supplier_id=u.account_id).first()
    if not m:
        return RQUERYFAIL, b""
    if m.status == Message.FORWARDED:
        return ROK, query_answer(message_id, smpp_time(m.forwarded_at or m.received_at), 2)
    if Message.unscoped.filter(pk=m.pk).filter(final_q()).exists():
        return ROK, query_answer(message_id, smpp_time(m.last_attempt_at or m.received_at),
                                 3 if m.client_code == "net:expired" else 5)
    return ROK, query_answer(message_id, "", 1)


@sync_to_async
@_retry
def carries_on(account_id):
    """Does this Supplier send wholesale SMS on their numbers bind (crm.Account.sms_onward)?"""
    from core.hotcache import cached
    from crm.models import Account
    return cached("sms_onward", account_id,
                  lambda: Account.unscoped.filter(pk=account_id, sms_onward=True).exists(), shared=True)


@sync_to_async
@_retry
def supplier_receipts(user_id, limit=50):
    from . import receipts
    return receipts.claim(user_id, limit=limit)


@sync_to_async
@_retry
def supplier_receipt_result(msg_pk, ok, error="", code=""):
    from . import receipts
    # Supplier receipt failures already return to pending immediately up to the cap.
    receipts.result(msg_pk, ok)


RMSGQFUL = 0x14
SLOW_DOWN = (RTHROTTLED, RMSGQFUL)  # "you're sending too fast" / "my queue is full": try again soon


@sync_to_async
@_retry
def delivery_throttled(msg_id, code=""):
    """The Client asked us to slow down (0x58 / 0x14). That isn't a failed delivery: put the SMS back in
    the queue without using up one of its tries, so it goes again in seconds, not after the minutes-long
    back-off for real failures (an OTP held for minutes is a lost OTP)."""
    from django.db.models import F
    from routetests import service as route_tests
    from .models import Message
    if route_tests.is_key(msg_id):
        return route_tests.answered(msg_id, False, "They asked us to slow down", code)
    Message.objects.filter(pk=msg_id, forward_attempts__gt=0).update(
        status=Message.RECEIVED, last_attempt_at=None, forward_attempts=F("forward_attempts") - 1, client_code=code,
        last_error="They asked us to slow down; trying again in a moment.")


@sync_to_async
@_retry
def delivery_result(msg_id, ok, error="", code=""):
    from routetests import service as route_tests
    from .models import Message
    if route_tests.is_key(msg_id):
        return route_tests.answered(msg_id, ok, error, code)
    if not ok and code == "net:disconnect":
        from django.db import transaction
        from .parts import copy_result
        # Keep the claim counted. A PDU that drops every bind must eventually stop.
        with transaction.atomic():
            msg = Message.objects.select_for_update().filter(
                pk=msg_id, status__in=[Message.RECEIVED, Message.FAILED],
                forward_attempts__gt=0, last_attempt_at__isnull=False).first()
            if not msg:
                return
            exhausted = msg.forward_attempts >= settings.FORWARD_MAX_ATTEMPTS
            fields = {"status": Message.FAILED if exhausted else Message.RECEIVED,
                      "last_error": error[:300], "client_code": code}
            Message.objects.filter(pk=msg_id).update(**fields, last_attempt_at=None)
            if exhausted:
                copy_result(msg_id, fields)
        return
    fields = {"status": Message.FORWARDED if ok else Message.FAILED, "last_error": error[:300], "client_code": code}
    if ok:
        fields["forwarded_at"] = timezone.now()
    Message.objects.filter(pk=msg_id).update(**fields)
    from .parts import copy_result
    copy_result(msg_id, fields)


class Session:
    def __init__(self, server, reader, writer):
        self.server, self.reader, self.writer = server, reader, writer
        self.user, self.mode, self.seq = None, None, 0
        self.inflight = {}  # seq -> (message id, sent at); a long SMS has one entry per part
        self.parts = PartTracker()
        self.closing = False
        self.unwritten_dlrs = {}  # pk -> claim time, before a sequence number is issued
        self.dlr_inflight = {}  # seq -> (wholesale message pk, sent at)
        self.reply_inflight = {}  # seq -> (wholesale reply pk, sent at)
        self.receipt_inflight = {}  # seq -> (sms message pk, sent at): receipts to a supplier
        self.late = {}  # seq -> (kind, id, timed out at): answers that came after DELIVERY_TIMEOUT
        self.tps = 0
        self.delivering = None  # the task sending them what's due, if one is running
        self.ip = (writer.get_extra_info("peername") or ("?",))[0]

    def next_seq(self):
        self.seq = self.seq % 0x7FFFFFFF + 1
        return self.seq

    async def send(self, data):
        self.writer.write(data)
        try:
            await asyncio.wait_for(self.writer.drain(), SEND_TIMEOUT)
        except asyncio.TimeoutError:
            self.close_reason = (f"They stopped reading from the connection for {SEND_TIMEOUT} s, so we closed it "
                                 "(they reconnect and get the rest).")
            self.writer.close()
            raise ConnectionError("partner not reading")


    @property
    def can_receive(self):
        return self.mode in (BIND_RX, BIND_TRX)

    async def run(self):
        try:
            while True:
                head = await self.reader.readexactly(16)
                length, cmd, status, seq = struct.unpack(">IIII", head)
                if length < 16 or length > 64 * 1024:
                    self.close_reason = f"They sent a malformed SMPP packet (length {length}), so we closed the connection."
                    break
                body = await self.reader.readexactly(length - 16) if length > 16 else b""
                if not await self.handle(cmd, status, seq, body):
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            self.close_reason = ("The connection closed without an unbind: their side or the network between us "
                                 "dropped it.")
        except Exception as e:
            self.close_reason = f"Error on our side: {type(e).__name__}."
            logger.exception("SMPP session error from %s", self.ip)
        finally:
            await self.close()

    async def handle(self, cmd, status, seq, body):
        if cmd in (BIND_RX, BIND_TX, BIND_TRX):
            return await self.bind(cmd, seq, body)
        if cmd == ENQUIRE_LINK:
            await self.send(pdu(ENQUIRE_LINK | RESP, ROK, seq))
            return True
        if cmd == UNBIND:
            await self.send(pdu(UNBIND | RESP, ROK, seq))
            self.close_reason = "They sent an unbind (a normal, deliberate disconnect from their side)."
            return False
        if cmd == GENERIC_NACK:
            # A nack can also answer a control PDU. Only consume a pending delivery.
            if not any(seq in pending for pending in (self.inflight, self.dlr_inflight,
                                                       self.reply_inflight, self.receipt_inflight)):
                return True
            logger.warning("generic_nack for deliver_sm seq=%d status=0x%02X", seq, status)
        delivery_answer = cmd in (DELIVER_SM | RESP, GENERIC_NACK)
        accepted = cmd == DELIVER_SM | RESP and status == ROK
        if delivery_answer and seq in self.dlr_inflight:
            mid, _ = self.dlr_inflight.pop(seq)
            await wholesale_dlr_result(mid, accepted, "" if accepted else f"SMPP error 0x{status:02X}",
                                       smpp_key(status))
            return True
        if delivery_answer and seq in self.reply_inflight:
            rid, _ = self.reply_inflight.pop(seq)
            await wholesale_reply_result(rid, accepted, "" if accepted else f"SMPP error 0x{status:02X}",
                                         smpp_key(status))
            return True
        if delivery_answer and seq in self.receipt_inflight:
            mid, _ = self.receipt_inflight.pop(seq)
            await supplier_receipt_result(mid, accepted)
            return True
        if delivery_answer and seq in self.late:
            # They answered after we gave up waiting (we were busy, or they were slow). If they took it,
            # record that now, so the receipt or reply isn't sent to them a second time.
            kind, key, _ = self.late.pop(seq)
            if accepted:
                done = {"dlr": wholesale_dlr_result, "reply": wholesale_reply_result, "sms": delivery_result,
                        "receipt": supplier_receipt_result}[kind]
                await done(key, True, "", smpp_key(status))
            return True
        if delivery_answer:
            msg = self.inflight.pop(seq, None)
            outcome = msg and self.parts.answer(msg[0], "ok" if accepted else "slow" if status in SLOW_DOWN
                                                else "fail")
            if outcome == "slow":
                await delivery_throttled(msg[0], smpp_key(status))
            elif outcome:
                await delivery_result(msg[0], accepted, "" if accepted else f"SMPP error 0x{status:02X}",
                                      smpp_key(status))
            return True
        if cmd & RESP:
            return True  # e.g. enquire_link_resp
        if not self.user:
            await self.send(pdu(cmd | RESP, RINVBNDSTS, seq))
            return True
        if cmd == SUBMIT_SM:
            return await self.submit(seq, body)
        if cmd == DATA_SM:
            try:
                submit_body = data_sm_as_submit(body)
            except (ValueError, IndexError):
                await self.send(pdu(DATA_SM | RESP, RSYSERR, seq, b"\0"))
                return True
            return await self.submit(seq, submit_body, resp_cmd=DATA_SM | RESP)
        if cmd == QUERY_SM:
            try:
                message_id, _ = cstr(body, 0)
                status, answer = await query_state(self.user.pk, message_id.strip())
            except (ValueError, IndexError):
                status, answer = RQUERYFAIL, b""
            await self.send(pdu(QUERY_SM | RESP, status, seq, answer))
            return True
        if cmd in (CANCEL_SM, REPLACE_SM):
            # A message we've taken is passed on straight away, so it can't be cancelled or changed.
            await self.send(pdu(cmd | RESP, RCANCELFAIL if cmd == CANCEL_SM else RREPLACEFAIL, seq))
            return True
        await self.send(pdu(GENERIC_NACK, RINVCMDID, seq))
        return True

    async def bind(self, cmd, seq, body):
        try:
            system_id, pos = cstr(body, 0)
            password, pos = cstr(body, pos)
        except ValueError:
            await self.send(pdu(cmd | RESP, RBINDFAIL, seq))
            return False
        if self.user:
            await self.send(pdu(cmd | RESP, RALYBND, seq))
            return True
        if self.server.locked_out(self.ip):
            # Too many failed binds from this address: answer without even checking, so nobody can keep
            # guessing passwords. Lifts by itself (see BIND_LOCKOUT).
            await self.send(pdu(cmd | RESP, RBINDFAIL, seq))
            return False
        user, err = await authenticate(system_id, password, self.ip)
        if user and user.role == user.CLIENT and cmd == BIND_TX:
            # a client that can't receive is no use
            await refused_async(user, "A client login bound as transmitter only. Clients must bind as receiver "
                                      "or transceiver to get their SMS.", self.ip, RBINDFAIL)
            user, err = None, RBINDFAIL
        if user and sum(1 for s in self.server.sessions if s.user and s.user.pk == user.pk) >= settings.SMPP_MAX_SESSIONS:
            # A partner stuck in a reconnect loop (or a script gone wrong) opening hundreds of connections would
            # slow every other partner on this process: each connection is checked for deliveries every second.
            await refused_async(user, f"Already {settings.SMPP_MAX_SESSIONS} connections open on this login (the "
                                      "most allowed per process). Close some before opening more.", self.ip, RBINDFAIL)
            user, err = None, RBINDFAIL
        if not user:
            if self.server.failed_bind(self.ip):
                from core import monitor
                monitor.record("smpp", f"Stopped answering binds from {self.ip} for {BIND_LOCKOUT[2] // 60} minutes: "
                                       f"{BIND_LOCKOUT[0]} failed binds in {BIND_LOCKOUT[1] // 60} minutes "
                                       f"(last tried {system_id!r}). Someone may be guessing passwords, or a "
                                       "customer has the wrong one.", level="warning")
            logger.warning("Bind refused for %r from %s (0x%02X)", system_id, self.ip, err)
            from core import monitor
            monitor.record("smpp", f"Bind refused for {system_id!r} from {self.ip}: "
                                   f"{REFUSALS.get(err, f'error 0x{err:02X}')}", level="warning")
            await self.send(pdu(cmd | RESP, err, seq))
            return False
        self.user, self.mode = user, cmd
        self.server.failures.pop(self.ip, None)
        if user.role == user.WHOLESALE:
            self.tps = await wholesale_settings(user.pk)
        self.server.sessions.add(self)
        await session_opened(user.pk, f"Bound as {BIND_NAMES.get(cmd, 'unknown')}.", self.ip)
        logger.info("%s bound as %s from %s", user.username, user.role, self.ip)
        await self.send(pdu(cmd | RESP, ROK, seq, b"switch\0"))
        return True

    def throttled(self):
        """Token bucket per SMPP user, shared by all of that user's sessions. With several SMPP processes,
        each one allows its share of the speed limit: the part of the login's connections it holds."""
        if not self.tps:
            return False
        now = asyncio.get_running_loop().time()
        rate = self.tps * self.server.share(self.user.pk)
        tokens, last = self.server.buckets.get(self.user.pk, (rate, now))
        tokens = min(rate, tokens + (now - last) * rate)
        if tokens < 1:
            self.server.buckets[self.user.pk] = (tokens, now)
            return True
        self.server.buckets[self.user.pk] = (tokens - 1, now)
        return False

    async def submit(self, seq, body, resp_cmd=SUBMIT_SM | RESP):
        """A submit_sm (or a data_sm turned into one; resp_cmd is then data_sm_resp)."""
        if self.user.role == self.user.WHOLESALE and self.mode != BIND_RX:
            if self.throttled():
                await self.send(pdu(resp_cmd, RTHROTTLED, seq, b"\0"))
                return True
            try:
                status, msg_id = await split_submit(self.user.pk, body)
            except Exception:
                logger.exception("wholesale submit_sm from %s failed", self.user.username)
                status, msg_id = RSYSERR, ""
            await self.send(pdu(resp_cmd, status, seq, msg_id.encode() + b"\0"))
            return True
        if self.user.role != self.user.SUPPLIER or self.mode == BIND_RX:
            await self.send(pdu(resp_cmd, RSUBMITFAIL, seq, b"\0"))
            return True
        try:
            status, msg_id = await split_submit(self.user.pk, body)
        except Exception:
            logger.exception("submit_sm from %s failed", self.user.username)
            await self.send(pdu(resp_cmd, RSYSERR, seq, b"\0"))
            return True
        await self.send(pdu(resp_cmd, status, seq, msg_id.encode() + b"\0"))
        return True

    @sync_to_async
    @_retry
    def release_dlrs(self, ids):
        from wholesale import engine
        count = engine.release_dlrs(ids, "Customer disconnected before confirming")
        if count:
            logger.info("Released %d wholesale receipt claims on disconnect", count)

    async def deliver_pending(self):
        if self.closing:
            return False
        now = asyncio.get_running_loop().time()
        for seq, (_, _, at) in list(self.late.items()):
            if now - at > LATE_ANSWER_SECONDS:
                self.late.pop(seq, None)
        # An answer can arrive (and remove the entry) while we await below, so pop with a default.
        for kind, inflight, give_up, who in (("sms", self.inflight, delivery_result, "client"),
                                             ("dlr", self.dlr_inflight, wholesale_dlr_result, "supplier"),
                                             ("reply", self.reply_inflight, wholesale_reply_result, "supplier"),
                                             ("receipt", self.receipt_inflight, supplier_receipt_result, "supplier")):
            for s, (key, sent) in list(inflight.items()):
                if now - sent > DELIVERY_TIMEOUT and inflight.pop(s, None) is not None:
                    self.late[s] = (kind, key, now)
                    if kind != "sms" or self.parts.answer(key, "fail"):
                        await give_up(key, False, f"No deliver_sm_resp from {who}", "net:noresp")
        if not (self.user and self.can_receive):
            return False
        room = self.room()
        if room <= 0:
            return False  # their window is full: nothing more until they answer (or the answers time out)
        more = False
        if self.user.role in (self.user.WHOLESALE, self.user.SUPPLIER):
            # One bind carries both streams (sms/streams.py), so a Supplier login gets both kinds of receipt:
            # wholesale receipts and handset replies for SMS we carried on, and receipts for SMS to our numbers
            # (if they asked and their account says so, sms/receipts.py).
            if self.user.role == self.user.WHOLESALE or await carries_on(self.user.account_id):
                if self.closing:
                    return False
                # A cancelled database await can still commit in the worker thread.
                claim = asyncio.create_task(wholesale_dlrs(self.user.account_id, limit=room))
                try:
                    got = await asyncio.shield(claim)
                except asyncio.CancelledError:
                    await self.release_dlrs([mid for mid, _ in await claim])
                    raise
                if self.closing:
                    await self.release_dlrs([mid for mid, _ in got])
                    return False
                self.unwritten_dlrs.update((mid, now) for mid, _ in got)
                try:
                    for mid, body in got:
                        if self.closing:
                            return False
                        seq = self.next_seq()
                        self.dlr_inflight[seq] = (mid, self.unwritten_dlrs.pop(mid))
                        await self.send(pdu(DELIVER_SM, ROK, seq, body))
                finally:
                    # A failed drain or cancelled round must not strand the tail.
                    pending = list(self.unwritten_dlrs)
                    self.unwritten_dlrs.clear()
                    if pending:
                        await self.release_dlrs(pending)
                if self.closing:
                    return False
                more |= len(got) >= room
                if self.room() > 0:
                    got = await wholesale_replies(self.user.account_id, limit=self.room())
                    for rid, body in got:
                        seq = self.next_seq()
                        self.reply_inflight[seq] = (rid, now)
                        await self.send(pdu(DELIVER_SM, ROK, seq, body))
            if self.room() > 0:
                room = self.room()
                got = await supplier_receipts(self.user.pk, limit=room)
                for mid, body in got:
                    seq = self.next_seq()
                    self.receipt_inflight[seq] = (mid, now)
                    await self.send(pdu(DELIVER_SM, ROK, seq, body))
                more |= len(got) >= room
            return more
        if self.user.role != self.user.CLIENT:
            return False
        got = await due_for(self.user.pk, [m for m, _ in self.inflight.values()], limit=room)
        for mid, src, dst, text in got:
            # A long SMS goes as parts (lesson 18), each its own deliver_sm in the window.
            bodies = build_delivers(src, dst, text, ref=self.next_seq())
            self.parts.sent(mid, len(bodies))
            for body in bodies:
                seq = self.next_seq()
                self.inflight[seq] = (mid, now)
                await self.send(pdu(DELIVER_SM, ROK, seq, body))
        return len(got) >= room

    def room(self):
        """How many more deliver_sm we may send them before they answer some (WINDOW in all, of every kind)."""
        busy = len(self.inflight) + len(self.dlr_inflight) + len(self.reply_inflight) + len(self.receipt_inflight)
        return max(0, WINDOW - busy)

    async def close(self):
        self.closing = True
        self.server.sessions.discard(self)
        # A paused worker may resume after another bind has reclaimed an expired
        # lease. Only release entries still within the original response window.
        def outstanding(window):
            for key, sent in list(window.values()):
                if asyncio.get_running_loop().time() - sent <= DELIVERY_TIMEOUT:
                    yield key

        for mid in set(outstanding(self.inflight)):
            await delivery_result(mid, False, "Client disconnected before confirming", "net:disconnect")
        self.inflight.clear()
        pending = list(self.unwritten_dlrs)
        self.unwritten_dlrs.clear()
        pending.extend(outstanding(self.dlr_inflight))
        self.dlr_inflight.clear()
        if pending:
            await self.release_dlrs(pending)
        for rid in outstanding(self.reply_inflight):
            await wholesale_reply_result(rid, False, "Customer disconnected before confirming", "net:disconnect")
        self.reply_inflight.clear()
        for mid in outstanding(self.receipt_inflight):
            await supplier_receipt_result(mid, False)
        self.receipt_inflight.clear()
        if self.user:
            await session_closed(self.user.pk, getattr(self, "close_reason", "") or "Connection closed.", self.ip)
        try:
            self.writer.close()
        except Exception:
            pass


# (failed binds, within seconds, then refuse that IP for seconds). Port 2775 is open to the internet until
# it is limited to known IPs, and SMPP passwords are at most 8 characters, so guessing must be slowed.
BIND_LOCKOUT = (10, 600, 900)
KNOWN_IPS_SECONDS = 30  # a new or edited login's IPs can connect within this long
STRANGER_NOTE_SECONDS = 3600
ALWAYS_KNOWN = ["127.0.0.0/8", "::1/128"]  # the server itself (health checks, local tools)


def _known_networks():
    """Every IP or range written on an enabled SMPP login, in every portal. Platform-level on purpose:
    the port is shared, so it answers any portal's partners (unscoped is deliberate here)."""
    import ipaddress
    from core.iplock import entries
    from crm.models import SmppUser
    nets = []
    specs = list(SmppUser.unscoped.filter(enabled=True).values_list("ip", flat=True))
    specs += ALWAYS_KNOWN + list(getattr(settings, "SMPP_ALWAYS_ALLOW", []))
    for spec in specs:
        for item in entries(spec):
            try:
                nets.append(ipaddress.ip_network(item, strict=False))
            except ValueError:
                pass
    return nets


known_networks = sync_to_async(_known_networks)


def ip_in(nets, ip):
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    return any(addr.version == n.version and addr in n for n in nets)


class SmppServer:
    def __init__(self, host="0.0.0.0", port=2775, poll=1.0, push_clients=False, reuse_port=False):
        """push_clients: also keep the binds we make to clients' own servers (sms/client_push.py); only one
        process may do that. reuse_port: several processes listen on the same port and the kernel spreads
        new connections between them (SMPP_WORKERS)."""
        self.host, self.port, self.poll = host, port, poll
        self.reuse_port = reuse_port
        self.totals = {}    # user id -> open connections in every process (read every SHARE_SECONDS)
        self.totals_at = 0.0
        self.push_clients, self.push = push_clients, None
        self.sessions = set()
        self.buckets = {}
        self.failures = {}  # ip -> [times of failed binds]
        self.locked = {}    # ip -> monotonic time the lockout ends
        self.known = None   # (when read, allowed networks) for SMPP_ONLY_KNOWN_IPS
        self.strangers = {} # ip -> when we last noted a refused unknown address
        self.server = None
        self.flushed_at = _monotonic()

    def locked_out(self, ip):
        until = self.locked.get(ip)
        if until and until > _monotonic():
            return True
        self.locked.pop(ip, None)
        return False

    def failed_bind(self, ip):
        """Note a failed bind. True if this one locks the address out."""
        limit, window, block = BIND_LOCKOUT
        now = _monotonic()
        times = [t for t in self.failures.get(ip, []) if t > now - window] + [now]
        self.failures[ip] = times
        if len(self.failures) > 10000:  # a flood from many addresses: keep memory bounded
            self.failures = {ip: times}
        if len(times) >= limit:
            self.locked[ip] = now + block
            self.failures.pop(ip, None)
            return True
        return False

    async def start(self):
        self.server = await asyncio.start_server(self._accept, self.host, self.port,
                                                 **({"reuse_port": True} if self.reuse_port else {}))
        self.port = self.server.sockets[0].getsockname()[1]
        self.task = asyncio.get_running_loop().create_task(self._deliver_loop())
        if self.push_clients:
            from .client_push import PushManager
            self.push = PushManager()
            self.push.start()
        logger.info("SMPP server listening on %s:%s", self.host, self.port)

    async def stop(self):
        self.task.cancel()
        await flush_refusals()
        if self.push:
            await self.push.stop()
        self.server.close()
        for s in list(self.sessions):
            s.writer.close()

    async def _accept(self, reader, writer):
        ip = (writer.get_extra_info("peername") or ("?",))[0]
        if settings.SMPP_ONLY_KNOWN_IPS and not await self.known_ip(ip):
            # Port 2775 answers only the addresses written on a login in some portal. Everyone else
            # (scanners, password guessers) is cut off before a single SMPP byte, like a firewall.
            writer.close()
            self.note_stranger(ip)
            return
        await Session(self, reader, writer).run()

    async def known_ip(self, ip):
        now = _monotonic()
        if self.known is None or now - self.known[0] > KNOWN_IPS_SECONDS:
            self.known = (now, await known_networks())
        return ip_in(self.known[1], ip)

    def note_stranger(self, ip):
        """One line on the Errors page per unknown address per hour, so a scan doesn't flood it."""
        now = _monotonic()
        if now - self.strangers.get(ip, -STRANGER_NOTE_SECONDS) < STRANGER_NOTE_SECONDS:
            return
        if len(self.strangers) > 10000:
            self.strangers = {}
        self.strangers[ip] = now
        from core import monitor
        monitor.record("smpp", f"Refused a connection from {ip}: that address isn't on any SMPP login's "
                               f"allowed IP list. If it's a partner, add their IP to their login.",
                       level="warning")

    def share(self, user_id):
        """Part of a login's connections this process holds (1.0 when it holds them all)."""
        here = sum(1 for s in self.sessions if s.user and s.user.pk == user_id)
        total = self.totals.get(user_id, 0)
        return min(1.0, here / total) if here and total > here else 1.0

    async def _refresh_totals(self):
        if _monotonic() - self.totals_at < SHARE_SECONDS:
            return
        self.totals_at = _monotonic()
        ids = {s.user.pk for s in self.sessions if s.user and s.tps}
        self.totals = await open_sessions(ids) if ids else {}

    async def _deliver_loop(self):
        from core.dbhealth import aheal
        while True:
            try:
                await aheal()  # reconnect after a database restart (otherwise stuck until we restart)
            except Exception:
                logger.exception("Database check failed")
            try:
                await self._refresh_totals()
            except Exception:
                logger.exception("Couldn't read connection counts")
            if _monotonic() - self.flushed_at >= refusals.FLUSH_SECONDS:
                self.flushed_at = _monotonic()
                await flush_refusals()  # counts of SMS sent back, kept in memory between writes
            # Each connection is served by its own task. A partner whose connection is slow to take data (a full
            # TCP buffer makes our send wait) or slow to answer only holds up its own deliveries, never anyone
            # else's. A connection that had a full batch waiting is served again straight away.
            more = False
            for s in list(self.sessions):
                task = s.delivering
                if task is None or task.done():
                    more |= bool(task and not task.cancelled() and task.result())
                    s.delivering = asyncio.get_running_loop().create_task(self._deliver(s))
            await asyncio.sleep(self.poll / 10 if more else self.poll)

    async def _deliver(self, s):
        try:
            return await asyncio.wait_for(s.deliver_pending(), DELIVER_ROUND_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("Delivery to %s took over %s s", s.user, DELIVER_ROUND_TIMEOUT)
        except (ConnectionError, OSError):
            pass  # that connection is closing; its own task tidies up
        except Exception:
            logger.exception("Delivery to %s failed", s.user)
        return False
