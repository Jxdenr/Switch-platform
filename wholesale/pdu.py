"""SMPP 3.4 pieces for wholesale: raw submit_sm parsing (so we can pass the message on to the
vendor byte for byte), submit_sm building, and delivery receipts in both directions.

Receipt text format (SMPP 3.4 Appendix B, used by nearly every SMSC):
  id:IIIIIIIIII sub:SSS dlvrd:DDD submit date:YYMMDDhhmm done date:YYMMDDhhmm stat:DDDDDDD err:E text:...
plus the TLVs receipted_message_id (0x001E), message_state (0x0427) and network_error_code (0x0423).
"""
import calendar
import re
import struct
import unicodedata
from datetime import datetime, timedelta, timezone as dt_tz

from sms.smpp_server import cstr, decode_text

TLV_RECEIPTED_ID, TLV_MESSAGE_STATE, TLV_NETWORK_ERROR, TLV_PAYLOAD = 0x001E, 0x0427, 0x0423, 0x0424
# Concatenation without a UDH: the long message's parts carry these TLVs instead (SMPP 3.4 5.3.2.22-24).
TLV_SAR_REF, TLV_SAR_TOTAL, TLV_SAR_SEQ = 0x020C, 0x020E, 0x020F
ESM_RECEIPT, ESM_UDHI = 0x04, 0x40

# message_state values (SMPP 3.4 5.2.28) and the stat words in receipt text
STATE_TO_STAT = {1: "ENROUTE", 2: "DELIVRD", 3: "EXPIRED", 4: "DELETED", 5: "UNDELIV", 6: "ACCEPTD",
                 7: "UNKNOWN", 8: "REJECTD"}
STAT_TO_STATE = {v: k for k, v in STATE_TO_STAT.items()}
# Vendors spell stats in many ways; map them to the standard words without changing their meaning.
STAT_ALIASES = {"DELIVERED": "DELIVRD", "DELIVRD": "DELIVRD", "DELIVR": "DELIVRD",
                "UNDELIVERABLE": "UNDELIV", "UNDELIVERED": "UNDELIV", "UNDELIV": "UNDELIV", "FAILED": "UNDELIV",
                "EXPIRED": "EXPIRED", "EXPIRD": "EXPIRED", "DELETED": "DELETED",
                "REJECTED": "REJECTD", "REJECTD": "REJECTD", "ACCEPTED": "ACCEPTD", "ACCEPTD": "ACCEPTD",
                "ENROUTE": "ENROUTE", "UNKNOWN": "UNKNOWN"}
FINAL_STATS = {"DELIVRD", "UNDELIV", "EXPIRED", "DELETED", "REJECTD", "UNKNOWN"}


def parse_submit_raw(body):
    """Every submit_sm field we need, with the short_message kept as raw bytes."""
    pos = 0
    service_type, pos = cstr(body, pos)
    src_ton, src_npi = body[pos], body[pos + 1]
    src, pos = cstr(body, pos + 2)
    dst_ton, dst_npi = body[pos], body[pos + 1]
    dst, pos = cstr(body, pos + 2)
    esm_class, protocol_id, priority = body[pos], body[pos + 1], body[pos + 2]
    _sched, pos = cstr(body, pos + 3)
    validity, pos = cstr(body, pos)
    registered, _replace, coding, _default_id, sm_len = body[pos:pos + 5]
    pos += 5
    sm = bytes(body[pos:pos + sm_len])
    pos += sm_len
    sar = {}
    while pos + 4 <= len(body):
        tag, length = struct.unpack(">HH", body[pos:pos + 4])
        value = bytes(body[pos + 4:pos + 4 + length])
        if tag == TLV_PAYLOAD and not sm:
            sm = value
        elif tag in (TLV_SAR_REF, TLV_SAR_TOTAL, TLV_SAR_SEQ) and value:
            sar[tag] = int.from_bytes(value, "big")
        pos += 4 + length
    ref = num = total = None
    if esm_class & ESM_UDHI and sm:
        ref, num, total = parse_udh(sm)
    elif len(sar) == 3:
        ref, num, total = sar[TLV_SAR_REF], sar[TLV_SAR_SEQ], sar[TLV_SAR_TOTAL]
    return dict(source=src, source_ton=src_ton, source_npi=src_npi, destination=dst, dest_ton=dst_ton,
                esm_class=esm_class, data_coding=coding, payload=sm, registered_delivery=registered,
                body=decode_text(sm, coding, esm_class), part_ref=ref, part_num=num, part_total=total,
                validity=validity)


def parse_udh(sm):
    """Concatenation info from a user data header: (reference, part number, total parts)."""
    try:
        udhl, pos = sm[0], 1
        while pos < 1 + udhl:
            iei, iel = sm[pos], sm[pos + 1]
            data = sm[pos + 2:pos + 2 + iel]
            if iei == 0x00 and iel == 3:
                return data[0], data[2], data[1]
            if iei == 0x08 and iel == 4:
                return (data[0] << 8) | data[1], data[3], data[2]
            pos += 2 + iel
    except IndexError:
        pass
    return None, None, None


def _add_months(at, months):
    year, month = divmod(at.year * 12 + at.month - 1 + months, 12)
    day = min(at.day, calendar.monthrange(year, month + 1)[1])
    return at.replace(year=year, month=month + 1, day=day)


def validity_deadline(value, now):
    """SMPP 3.4 absolute time or relative period, with tenths and quarter-hour offsets."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{15}[R+-]", value):
        return None
    year, month, day, hour, minute, second = (int(value[i:i + 2]) for i in range(0, 12, 2))
    micros, offset = int(value[12]) * 100000, int(value[13:15])
    if hour > 23 or minute > 59 or second > 59 or offset > 48:
        return None
    try:
        if value[-1] == "R":
            if offset or month > 11 or day > 30:
                return None
            return _add_months(now, year * 12 + month) + timedelta(
                days=day, hours=hour, minutes=minute, seconds=second, microseconds=micros)
        zone = dt_tz(timedelta(minutes=offset * (15 if value[-1] == "+" else -15)))
        return datetime(2000 + year, month, day, hour, minute, second, micros, zone).astimezone(dt_tz.utc)
    except (ValueError, OverflowError):
        return None


def remaining_validity(deadline, now):
    """Round down to SMPP tenths. None means too late to submit, empty means unrestricted."""
    if deadline is None:
        return ""
    if deadline - now < timedelta(milliseconds=100):
        return None
    months = (deadline.year - now.year) * 12 + deadline.month - now.month
    if _add_months(now, months) > deadline:
        months -= 1
    rest = deadline - _add_months(now, months)
    years, months = divmod(months, 12)
    hours, seconds = divmod(rest.seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return (f"{years:02}{months:02}{rest.days:02}{hours:02}{minutes:02}{seconds:02}"
            f"{rest.microseconds // 100000}00R")


def submit_sm(source, source_ton, source_npi, destination, esm_class, data_coding, payload, registered=1, sar=None, validity=""):
    """Build a submit_sm body. The message bytes go through unchanged (UDH, coding and all).
    `sar` is (reference, part number, total parts) for a part the customer sent with sar_ TLVs
    rather than a UDH: they go on as the same TLVs, or the handset would show separate SMS."""
    head = (b"\0" + bytes([source_ton, source_npi]) + source.encode("latin-1", "replace")[:20] + b"\0"
            + bytes([1, 1]) + destination.encode()[:20] + b"\0"
            + bytes([esm_class & ESM_UDHI, 0, 0]) + b"\0" + validity.encode("ascii")
            + b"\0" + bytes([registered, 0, data_coding, 0]))
    if len(payload) <= 254:
        body = head + bytes([len(payload)]) + payload
    else:
        body = head + b"\0" + struct.pack(">HH", TLV_PAYLOAD, len(payload)) + payload
    if sar and not esm_class & ESM_UDHI:
        ref, num, total = sar
        body += (struct.pack(">HHH", TLV_SAR_REF, 2, ref & 0xFFFF) + struct.pack(">HHB", TLV_SAR_TOTAL, 1, total & 0xFF)
                 + struct.pack(">HHB", TLV_SAR_SEQ, 1, num & 0xFF))
    return body


def auto_ton(source):
    """International number -> TON 1/NPI 1; short code -> 3/0; alphanumeric -> 5/0."""
    s = source.lstrip("+")
    if s.isdigit():
        return (1, 1) if len(s) > 8 else (3, 0)
    return 5, 0


# ---------- receipts ----------

DATE = r"(\d{10,12})"
RX = {k: re.compile(p, re.I) for k, p in {
    "id": r"\bid:\s*([^\s]+)", "sub": r"\bsub:\s*(\d+)", "dlvrd": r"\bdlvrd:\s*(\d+)",
    "submit": r"submit\s*date:\s*" + DATE, "done": r"done\s*date:\s*" + DATE,
    "stat": r"\bstat:\s*([A-Za-z_]+)", "err": r"\berr:\s*([0-9A-Za-z]+)"}.items()}


def normal_stat(raw):
    return STAT_ALIASES.get((raw or "").upper(), (raw or "").upper()[:7])


def parse_receipt(esm_class, text_bytes, tlvs):
    """A vendor's deliver_sm receipt -> dict(id, stat, err, network_error, done_at, raw).
    The TLVs win over the text when both are present (they are less often mangled)."""
    text = text_bytes.decode("latin-1", "replace") if isinstance(text_bytes, (bytes, bytearray)) else text_bytes
    # Vendors copy the first bytes of the message into text:, raw: a UDH or UCS-2 text puts NUL bytes
    # there, which the database refuses, and the whole receipt was lost. Drop them; nothing reads them.
    text = text.replace("\0", "")
    found = {k: (m.group(1) if (m := rx.search(text)) else "") for k, rx in RX.items()}
    msg_id = tlvs.get(TLV_RECEIPTED_ID, b"").rstrip(b"\0").decode("latin-1") or found["id"]
    stat = normal_stat(found["stat"])
    if TLV_MESSAGE_STATE in tlvs and tlvs[TLV_MESSAGE_STATE]:
        stat = STATE_TO_STAT.get(tlvs[TLV_MESSAGE_STATE][0], stat)
    net_err = ""
    if len(tlvs.get(TLV_NETWORK_ERROR, b"")) == 3:
        t, code = tlvs[TLV_NETWORK_ERROR][0], struct.unpack(">H", tlvs[TLV_NETWORK_ERROR][1:])[0]
        net_err = f"{t}:{code}"
    return dict(id=msg_id.strip(), stat=stat, err=found["err"][:10], network_error=net_err,
                done_at=parse_date(found["done"]), raw=text[:300])


def parse_date(s):
    if not s:
        return None
    # Pick the format by length: strptime accepts one-digit fields, so trying the seconds format on
    # a 10-digit YYMMDDhhmm date would misread "2612100643" (06:43) as 06:04:03.
    fmt = {10: "%y%m%d%H%M", 12: "%y%m%d%H%M%S"}.get(len(s))
    if not fmt:
        return None
    try:
        return datetime.strptime(s, fmt).replace(tzinfo=dt_tz.utc)
    except ValueError:
        return None


def is_receipt(esm_class, text_bytes, tlvs):
    return bool(esm_class & ESM_RECEIPT) or TLV_RECEIPTED_ID in tlvs or (
        isinstance(text_bytes, (bytes, bytearray)) and text_bytes[:3].lower() == b"id:")


def parse_deliver(body):
    """deliver_sm body -> (esm_class, short_message bytes, {tag: value})."""
    pos = 0
    _st, pos = cstr(body, pos)
    _src, pos = cstr(body, pos + 2)
    _dst, pos = cstr(body, pos + 2)
    esm_class = body[pos]
    _sched, pos = cstr(body, pos + 3)
    _valid, pos = cstr(body, pos)
    sm_len = body[pos + 4]
    pos += 5
    sm = bytes(body[pos:pos + sm_len])
    pos += sm_len
    tlvs = {}
    while pos + 4 <= len(body):
        tag, length = struct.unpack(">HH", body[pos:pos + 4])
        tlvs[tag] = bytes(body[pos + 4:pos + 4 + length])
        pos += 4 + length
    return esm_class, sm, tlvs


def _reply_address(value):
    """cstr preserves each wire byte as Latin-1. Prefer valid UTF-8 before clipping."""
    try:
        value = value.encode("latin-1").decode("utf-8")
    except UnicodeDecodeError:
        pass
    return "".join(str(unicodedata.decimal(ch, ch)) for ch in value[:21])


def parse_mo(body):
    """A vendor's deliver_sm that isn't a receipt (a handset's reply) -> dict of its fields."""
    pos = 0
    _st, pos = cstr(body, pos)
    src, pos = cstr(body, pos + 2)
    dst, pos = cstr(body, pos + 2)
    src, dst = _reply_address(src), _reply_address(dst)
    esm_class = body[pos]
    _sched, pos = cstr(body, pos + 3)
    _valid, pos = cstr(body, pos)
    coding, sm_len = body[pos + 2], body[pos + 4]
    pos += 5
    sm = bytes(body[pos:pos + sm_len])
    pos += sm_len
    while pos + 4 <= len(body):
        tag, length = struct.unpack(">HH", body[pos:pos + 4])
        if tag == TLV_PAYLOAD and not sm:
            sm = bytes(body[pos + 4:pos + 4 + length])
        pos += 4 + length
    return dict(source=src, destination=dst, esm_class=esm_class, data_coding=coding, payload=sm,
                body=decode_text(sm, coding, esm_class))


def build_mo(source, destination, esm_class, data_coding, payload):
    """deliver_sm body carrying a handset's reply to a customer: FROM the handset TO the sender ID or
    number they replied to. The bytes go through unchanged (a UDH stays, with esm_class 0x40)."""
    s_ton, s_npi = auto_ton(source)
    d_ton, d_npi = auto_ton(destination)
    head = (b"\0" + bytes([s_ton, s_npi]) + source.encode("latin-1", "replace")[:20] + b"\0"
            + bytes([d_ton, d_npi]) + destination.encode("latin-1", "replace")[:20] + b"\0"
            + bytes([esm_class & ESM_UDHI, 0, 0]) + b"\0\0" + bytes([0, 0, data_coding, 0]))
    if len(payload) <= 254:
        return head + bytes([len(payload)]) + payload
    return head + b"\0" + struct.pack(">HH", TLV_PAYLOAD, len(payload)) + payload


def receipt_text(message_id, stat, err, submit_at, done_at, body=""):
    dlvrd = "001" if stat == "DELIVRD" else "000"
    sd = submit_at.strftime("%y%m%d%H%M") if submit_at else "0000000000"
    dd = done_at.strftime("%y%m%d%H%M") if done_at else sd
    return (f"id:{message_id} sub:001 dlvrd:{dlvrd} submit date:{sd} done date:{dd} "
            f"stat:{stat} err:{(err or '000')[:3].rjust(3, '0')} text:{(body or '')[:20]}")


def build_receipt(source, destination, message_id, stat, err, submit_at, done_at, body="", network_error=""):
    """deliver_sm body carrying a receipt to a customer. Addresses are swapped, as the spec says:
    the receipt comes FROM the handset number TO the original sender. The vendor's network_error_code
    ("type:code") is passed through as its TLV, so the customer sees the real network error too."""
    text = receipt_text(message_id, stat, err, submit_at, done_at, body).encode("latin-1", "replace")
    d_ton, d_npi = auto_ton(source)
    head = (b"\0" + bytes([1, 1]) + destination.encode()[:20] + b"\0"
            + bytes([d_ton, d_npi]) + source.encode("latin-1", "replace")[:20] + b"\0"
            + bytes([ESM_RECEIPT, 0, 0]) + b"\0\0" + bytes([0, 0, 0, 0]) + bytes([len(text)]) + text)
    mid = message_id.encode() + b"\0"
    head += struct.pack(">HH", TLV_RECEIPTED_ID, len(mid)) + mid
    head += struct.pack(">HHB", TLV_MESSAGE_STATE, 1, STAT_TO_STATE.get(stat, 7))
    t, _, c = (network_error or "").partition(":")
    if t.isdigit() and c.isdigit() and int(t) < 256 and int(c) < 65536:
        head += struct.pack(">HHBH", TLV_NETWORK_ERROR, 3, int(t), int(c))
    return head


# ---------- vendor message ID formats ----------

HEX = re.compile(r"^[0-9a-fA-F]+$")


def id_alternative(raw):
    """Vendors often answer submit_sm_resp with one base and put the other in the receipt.
    Store the hex-read value as decimal so either form matches later."""
    raw = (raw or "").strip().lower()
    if raw and HEX.match(raw) and len(raw) <= 30:
        return str(int(raw, 16))
    return ""


def id_candidates(dlr_id):
    """Every spelling of a receipt ID that could be the ID from submit_sm_resp."""
    x = (dlr_id or "").strip().lower()
    out = {x, x.lstrip("0") or "0"}
    if x.isdigit() and len(x) <= 30:
        out.add(format(int(x), "x"))
    if x and HEX.match(x) and len(x) <= 30:
        out.add(str(int(x, 16)))
    return {o for o in out if o}
