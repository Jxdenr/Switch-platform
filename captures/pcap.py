"""Read, trim, mask and summarise packet captures (pcap files) of SMPP traffic.

Standard library only: the capture agent on the server (captures/agent.py) imports this without
Django, so it can cut a raw capture down to one bind before anything is kept on disk.

What it does with a raw capture:
1. Splits packets into TCP connections and puts each side's bytes back in order.
2. Reads the SMPP messages (PDUs) in each direction.
3. Keeps only the connections that belong to the bind being captured (see ``Rule``).
4. Optionally blanks out passwords and message text in the kept packets.
5. Writes the kept packets to a new pcap and returns plain facts for captures/explain.py.
"""
import hashlib
import ipaddress
import struct
from dataclasses import dataclass, field

# --- SMPP ------------------------------------------------------------------------------------

RESP = 0x80000000
GENERIC_NACK = 0x80000000
BIND_RX, BIND_TX, BIND_TRX = 0x01, 0x02, 0x09
BINDS = {BIND_RX: "receiver", BIND_TX: "transmitter", BIND_TRX: "transceiver"}
SUBMIT_SM, DELIVER_SM, DATA_SM = 0x04, 0x05, 0x103
MESSAGES = {SUBMIT_SM, DELIVER_SM, DATA_SM}
UNBIND, ENQUIRE_LINK = 0x06, 0x15
MESSAGE_PAYLOAD_TLV = 0x0424
MIN_PDU, MAX_PDU = 16, 70000

# SMPP 3.4 command_status codes we explain by name.
STATUS = {
    0x00: ("ESME_ROK", "OK"),
    0x01: ("ESME_RINVMSGLEN", "message length is invalid"),
    0x02: ("ESME_RINVCMDLEN", "command length is invalid"),
    0x03: ("ESME_RINVCMDID", "command not recognised"),
    0x04: ("ESME_RINVBNDSTS", "not allowed in the current bind state (e.g. sending before logging in)"),
    0x05: ("ESME_RALYBND", "already bound (too many sessions for this login)"),
    0x08: ("ESME_RSYSERR", "system error on their platform"),
    0x0A: ("ESME_RINVSRCADR", "sender (source address) refused"),
    0x0B: ("ESME_RINVDSTADR", "destination number refused"),
    0x0D: ("ESME_RBINDFAIL", "bind refused (often the IP isn't allowed or the account is off)"),
    0x0E: ("ESME_RINVPASWD", "wrong password"),
    0x0F: ("ESME_RINVSYSID", "username (system ID) not recognised"),
    0x14: ("ESME_RMSGQFUL", "their message queue is full"),
    0x45: ("ESME_RSUBMITFAIL", "message refused"),
    0x58: ("ESME_RTHROTTLED", "sending too fast (throttled)"),
    0x61: ("ESME_RINVSCHED", "scheduled delivery time is invalid"),
    0x62: ("ESME_RINVEXPIRY", "validity period is invalid"),
    0xFF: ("ESME_RUNKNOWNERR", "unknown error"),
}


def status_name(code):
    return STATUS.get(code, (f"0x{code:08X}", "error code not in the SMPP standard"))


def _cstr(data, pos, limit):
    """(value, start, end) of a null-terminated string from pos; end is the null's index."""
    end = data.find(b"\0", pos, limit)
    if end < 0:
        raise ValueError("unterminated string")
    return data[pos:end], pos, end


def bind_fields(body):
    """system_id, (password start, end), system_type, interface_version, relative to body."""
    sid, _, e = _cstr(body, 0, len(body))
    pw, ps, pe = _cstr(body, e + 1, len(body))
    st, _, e = _cstr(body, pe + 1, len(body))
    version = body[e + 1] if e + 1 < len(body) else None
    return sid.decode("latin-1"), pw, (ps, pe), st.decode("latin-1"), version


def message_text_ranges(cmd, body):
    """[(start, end)] of message text (short_message and message_payload) inside a message body,
    and whether it is a delivery receipt (receipts are kept: they are status, not content)."""
    n = len(body)
    _, _, e = _cstr(body, 0, n)                      # service_type
    p = e + 3                                         # source ton, npi
    _, _, e = _cstr(body, p, n)                       # source_addr
    p = e + 3                                         # dest ton, npi
    _, _, e = _cstr(body, p, n)                       # destination_addr
    p = e + 1
    esm = body[p]
    receipt = bool(esm & 0x3C) and (esm & 0x3C) in (0x04, 0x08)
    ranges = []
    if cmd == DATA_SM:
        p += 3                                        # esm_class, registered_delivery, data_coding
    else:
        p += 3                                        # esm_class, protocol_id, priority_flag
        _, _, e = _cstr(body, p, n)                   # schedule_delivery_time
        _, _, e = _cstr(body, e + 1, n)               # validity_period
        p = e + 1 + 4                                 # registered_delivery, replace, data_coding, default id
        sm_len = body[p]
        p += 1
        if sm_len:
            ranges.append((p, min(p + sm_len, n)))
        p += sm_len
    while p + 4 <= n:                                 # optional TLVs
        tag, length = struct.unpack(">HH", body[p:p + 4])
        if tag == MESSAGE_PAYLOAD_TLV and length:
            ranges.append((p + 4, min(p + 4 + length, n)))
        p += 4 + length
    return ranges, receipt


# --- pcap files ------------------------------------------------------------------------------

LINK_ETHERNET, LINK_RAW, LINK_RAW2, LINK_SLL, LINK_SLL2, LINK_NULL = 1, 101, 12, 113, 276, 0


@dataclass
class PcapFile:
    header: bytes
    endian: str
    linktype: int
    records: list  # [(record header bytes, bytearray packet data)]


def read_pcap(path, max_packets=None):
    with open(path, "rb") as f:
        head = f.read(24)
        if len(head) < 24:
            raise ValueError("Not a pcap file (too short).")
        magic = head[:4]
        if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
            endian = "<"
        elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
            endian = ">"
        else:
            raise ValueError("Not a classic pcap file.")
        linktype = struct.unpack(endian + "I", head[20:24])[0] & 0x0FFFFFFF
        ns = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
        records = []
        while max_packets is None or len(records) < max_packets:
            rh = f.read(16)
            if len(rh) < 16:
                break
            sec, frac, incl, _orig = struct.unpack(endian + "IIII", rh)
            data = f.read(incl)
            if len(data) < incl:
                break  # cut short while tcpdump was stopping
            records.append((rh, bytearray(data), sec + frac / (1e9 if ns else 1e6)))
    return PcapFile(head, endian, linktype, records)


def write_pcap(path, pcap, indexes):
    with open(path, "wb") as f:
        f.write(pcap.header)
        for i in indexes:
            rh, data, _ = pcap.records[i]
            f.write(rh)
            f.write(bytes(data))


def write_new_pcap(path, packets, linktype=LINK_ETHERNET):
    """Write [(timestamp, bytes)] as a new pcap (used by tests)."""
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 262144, linktype))
        for ts, data in packets:
            f.write(struct.pack("<IIII", int(ts), int(round((ts % 1) * 1e6)), len(data), len(data)))
            f.write(data)


@dataclass
class Packet:
    index: int
    ts: float
    src: str
    dst: str
    sport: int
    dport: int
    flags: int
    seq: int
    off: int     # where the TCP payload starts in the packet data
    length: int  # payload length

    SYN, ACK, FIN, RST = 0x02, 0x10, 0x01, 0x04


def _ip_start(data, linktype):
    """(offset of the IP header, IP version) or (None, None)."""
    if linktype == LINK_ETHERNET:
        if len(data) < 14:
            return None, None
        p, etype = 14, struct.unpack(">H", data[12:14])[0]
        while etype in (0x8100, 0x88A8) and len(data) >= p + 4:  # VLAN tags
            etype = struct.unpack(">H", data[p + 2:p + 4])[0]
            p += 4
    elif linktype == LINK_SLL:
        if len(data) < 16:
            return None, None
        p, etype = 16, struct.unpack(">H", data[14:16])[0]
    elif linktype == LINK_SLL2:
        if len(data) < 20:
            return None, None
        p, etype = 20, struct.unpack(">H", data[0:2])[0]
    elif linktype == LINK_NULL:
        p, etype = 4, (0x0800 if data[:4] in (b"\x02\0\0\0", b"\0\0\0\x02") else 0x86DD)
    elif linktype in (LINK_RAW, LINK_RAW2):
        p = 0
        etype = 0x0800 if data and data[0] >> 4 == 4 else 0x86DD
    else:
        return None, None
    return (p, 4) if etype == 0x0800 else (p, 6) if etype == 0x86DD else (None, None)


def parse_packet(index, ts, data, linktype):
    p, ver = _ip_start(data, linktype)
    if p is None:
        return None
    if ver == 4:
        if len(data) < p + 20 or data[p] >> 4 != 4:
            return None
        ihl = (data[p] & 0x0F) * 4
        total = struct.unpack(">H", data[p + 2:p + 4])[0]
        frag = struct.unpack(">H", data[p + 6:p + 8])[0]
        if data[p + 9] != 6 or frag & 0x1FFF:
            return None
        src = str(ipaddress.IPv4Address(bytes(data[p + 12:p + 16])))
        dst = str(ipaddress.IPv4Address(bytes(data[p + 16:p + 20])))
        t, ip_end = p + ihl, min(len(data), p + total)
    else:
        if len(data) < p + 40 or data[p + 6] != 6:
            return None
        plen = struct.unpack(">H", data[p + 4:p + 6])[0]
        src = str(ipaddress.IPv6Address(bytes(data[p + 8:p + 24])))
        dst = str(ipaddress.IPv6Address(bytes(data[p + 24:p + 40])))
        t, ip_end = p + 40, min(len(data), p + 40 + plen)
    if ip_end < t + 20:
        return None
    sport, dport, seq = struct.unpack(">HHI", data[t:t + 8])
    doff = (data[t + 12] >> 4) * 4
    flags = data[t + 13]
    off = t + doff
    return Packet(index, ts, src, dst, sport, dport, flags, seq, off, max(0, ip_end - off))


# --- TCP connections -------------------------------------------------------------------------

@dataclass
class Pdu:
    cmd: int
    status: int
    seq: int
    start: int   # offset in this direction's byte stream
    body: bytes
    ts: float


@dataclass
class Side:
    ip: str
    port: int
    isn: int = None
    segments: list = field(default_factory=list)  # (relative seq, length, packet)
    data: bytes = b""
    gap: bool = False
    pdus: list = field(default_factory=list)
    not_smpp: bool = False
    records: list = None  # the capture's packets, so masking edits them in place
    rel: list = field(default_factory=list)  # (relative seq, packet), in stream order

    @property
    def addr(self):
        return f"[{self.ip}]:{self.port}" if ":" in self.ip else f"{self.ip}:{self.port}"


@dataclass
class Conn:
    a: Side
    b: Side
    packets: list = field(default_factory=list)
    syn_from: str = None        # "a" or "b": who opened the connection
    synacks: int = 0
    syns: int = 0
    rst_from: list = field(default_factory=list)
    fin_from: list = field(default_factory=list)

    def side(self, ip, port):
        return "a" if (self.a.ip, self.a.port) == (ip, port) else "b"

    @property
    def client(self):
        return self.a if self.syn_from != "b" else self.b

    @property
    def server(self):
        return self.b if self.syn_from != "b" else self.a


def connections(pcap):
    conns = {}
    for i, (_, data, ts) in enumerate(pcap.records):
        pk = parse_packet(i, ts, data, pcap.linktype)
        if not pk:
            continue
        key = tuple(sorted([(pk.src, pk.sport), (pk.dst, pk.dport)]))
        c = conns.get(key)
        if c is None or (pk.flags & Packet.SYN and not pk.flags & Packet.ACK and c.packets
                         and (c.fin_from or c.rst_from)):
            # A fresh SYN after the old connection closed on the same ports is a new connection.
            c = Conn(Side(pk.src, pk.sport, records=pcap.records), Side(pk.dst, pk.dport, records=pcap.records))
            conns[(key, i)] = c
            conns[key] = c
        c.packets.append(pk)
        who = c.side(pk.src, pk.sport)
        me = getattr(c, who)
        if pk.flags & Packet.SYN:
            me.isn = (pk.seq + 1) & 0xFFFFFFFF
            if pk.flags & Packet.ACK:
                c.synacks += 1
            else:
                c.syns += 1
                c.syn_from = c.syn_from or who
        if pk.flags & Packet.RST:
            c.rst_from.append(who)
        if pk.flags & Packet.FIN:
            c.fin_from.append(who)
        if pk.length:
            me.segments.append(pk)
    seen, out = set(), []
    for c in conns.values():
        if id(c) not in seen:
            seen.add(id(c))
            out.append(c)
    for c in out:
        for s in (c.a, c.b):
            _assemble(s)
    return out


def _assemble(side):
    if not side.segments:
        return
    if side.isn is None:
        side.isn = min(side.segments, key=lambda p: p.seq).seq
    buf = bytearray()
    for pk in sorted(side.segments, key=lambda p: ((p.seq - side.isn) & 0xFFFFFFFF, p.index)):
        rel = (pk.seq - side.isn) & 0xFFFFFFFF
        side.rel.append((rel, pk))
        if rel > len(buf):
            side.gap = True   # bytes missing from the capture: stop reading this direction here
            continue
        if side.gap:
            continue
        end = rel + pk.length
        if end > len(buf):
            buf += side.records[pk.index][1][pk.off:pk.off + pk.length][len(buf) - rel:]
    side.data = bytes(buf)
    _read_pdus(side)


def _ts_at(side, offset):
    """When the byte at `offset` first arrived."""
    best = None
    for rel, pk in side.rel:
        if rel <= offset < rel + pk.length and (best is None or pk.ts < best):
            best = pk.ts
    return best


def _read_pdus(side):
    d, p = side.data, 0
    while p + 16 <= len(d):
        length, cmd, status, seq = struct.unpack(">IIII", d[p:p + 16])
        if not MIN_PDU <= length <= MAX_PDU:
            side.not_smpp = True
            return
        if p + length > len(d):
            return
        side.pdus.append(Pdu(cmd, status, seq, p, d[p + 16:p + length], _ts_at(side, p + length - 1)))
        p += length


def mask(side, start, end, fill):
    """Overwrite stream bytes [start, end) in every packet that carried them (resends too)."""
    if end <= start:
        return
    for rel, pk in side.rel:
        a, b = max(start, rel), min(end, rel + pk.length)
        if a < b:
            data = side.records[pk.index][1]
            for k in range(a - rel, b - rel):
                data[pk.off + k] = fill


# --- choosing the bind's connections ---------------------------------------------------------

@dataclass
class Rule:
    """Which connections belong to the bind being captured.

    side "in":  they connect to us (an SMPP user). We are the server on `port`.
    side "out": we connect to them (an SMSC or vendor bind) at one of `peer_ips` on `port`.
    A connection is kept when its bind (login) uses `system_id`. A connection with no login in
    the capture (it was already up, or never got that far) is kept only when we can be sure it is
    this bind's: for "in", the peer IP is in this bind's allowed IPs and `exclusive` says no
    other bind on the platform shares those IPs; connections that never sent any SMPP at all
    (only a TCP handshake) need just the IP match. For "out", the host and port matched, and
    `exclusive` says no other bind on the platform uses the same host and port.
    """
    side: str
    port: int
    system_id: str
    peer_ips: list = field(default_factory=list)
    exclusive: bool = False
    local_ips: list = field(default_factory=list)


def _orient(c, rule):
    """(us, them) for a connection, or None if it isn't the right shape for this rule."""
    if c.syn_from is None:
        # Opened before the capture started: the side that sent a bind is the client.
        for s, o in ((c.a, c.b), (c.b, c.a)):
            if any(p.cmd in BINDS for p in s.pdus):
                c.syn_from = "a" if s is c.a else "b"
                break
        else:
            # Otherwise the side on the SMPP port is the server.
            if rule.side == "in":
                c.syn_from = "a" if c.b.port == rule.port and c.a.port != rule.port else "b"
            else:
                c.syn_from = "a" if c.b.ip in rule.peer_ips else "b"
    client, server = c.client, c.server
    if rule.side == "in":
        if server.port != rule.port or (rule.local_ips and server.ip not in rule.local_ips):
            return None
        return server, client
    if server.port != rule.port or (rule.peer_ips and server.ip not in rule.peer_ips):
        return None
    return client, server


def _login(client):
    for p in client.pdus:
        if p.cmd in BINDS:
            try:
                return bind_fields(p.body)[0]
            except (ValueError, IndexError):
                return ""
    return None


def select(conns, rule):
    """(kept [(conn, us, them)], other_logins count, unattributed count)."""
    kept, other, unknown = [], 0, 0
    for c in conns:
        o = _orient(c, rule)
        if not o:
            continue
        us, them = o
        client = them if rule.side == "in" else us
        login = _login(client)
        if login is not None:
            if login == rule.system_id:
                kept.append((c, us, them))
            else:
                other += 1
            continue
        has_smpp = bool(c.a.data or c.b.data)
        if rule.side == "in":
            ip_ok = bool(rule.peer_ips) and them.ip in rule.peer_ips
            ok = ip_ok and (rule.exclusive or not has_smpp)
        else:
            ok = rule.exclusive or not has_smpp
        if ok:
            kept.append((c, us, them))
        else:
            unknown += 1
    return kept, other, unknown


# --- facts -----------------------------------------------------------------------------------

def password_hash(salt, password):
    if isinstance(password, str):
        password = password.encode("latin-1", "replace")
    return hashlib.sha256(salt.encode() + b"\0" + password).hexdigest()


def conn_facts(c, us, them, salt):
    who = lambda s: "us" if s is us else "them"
    f = {"us": us.addr, "them": them.addr, "opened_by": who(c.client) if c.syn_from else None,
         "start": c.packets[0].ts, "end": c.packets[-1].ts, "packets": len(c.packets),
         "syn": c.syns, "synack": c.synacks > 0,
         # Open when we saw the handshake answered, saw data, or it was already open (no SYN seen).
         "established": c.synacks > 0 or bool(us.data or them.data) or c.syns == 0,
         "reset_by": who(getattr(c, c.rst_from[0])) if c.rst_from else None,
         "closed_by": who(getattr(c, c.fin_from[0])) if c.fin_from else None,
         "not_smpp": us.not_smpp or them.not_smpp, "gap": us.gap or them.gap,
         "binds": [], "enquire": {"us_sent": 0, "us_answered": 0, "them_sent": 0, "them_answered": 0},
         "messages": {"us_sent": 0, "us_ok": 0, "them_sent": 0, "them_ok": 0}, "errors": {},
         "unbind_by": [], "nack_by": [], "first_data": None}
    replies = {}
    for s in (us, them):
        for p in s.pdus:
            if p.cmd & RESP:
                replies.setdefault((who(s), p.cmd & ~RESP, p.seq), p)
    for s in (us, them):
        me, other = who(s), "them" if s is us else "us"
        for p in s.pdus:
            if f["first_data"] is None or (p.ts or 0) < f["first_data"]:
                f["first_data"] = p.ts
            reply = replies.get((other, p.cmd, p.seq)) if not p.cmd & RESP else None
            if p.cmd in BINDS:
                try:
                    sid, pw, _, st, ver = bind_fields(p.body)
                except (ValueError, IndexError):
                    sid, pw, st, ver = "?", b"", "", None
                f["binds"].append({"by": me, "mode": BINDS[p.cmd], "system_id": sid, "password_len": len(pw),
                                   "password_hash": password_hash(salt, pw), "system_type": st,
                                   "version": f"{ver >> 4}.{ver & 15}" if ver is not None else "",
                                   "status": reply.status if reply else None, "ts": p.ts,
                                   "reply_secs": round(reply.ts - p.ts, 3) if reply and reply.ts and p.ts else None})
            elif p.cmd == ENQUIRE_LINK:
                f["enquire"][f"{me}_sent"] += 1
                f["enquire"][f"{me}_answered"] += bool(reply)
            elif p.cmd in MESSAGES:
                f["messages"][f"{me}_sent"] += 1
                if reply and reply.status == 0:
                    f["messages"][f"{me}_ok"] += 1
                elif reply:
                    key = f"{other}:{reply.status}"   # who refused it, and why
                    f["errors"][key] = f["errors"].get(key, 0) + 1
            elif p.cmd == UNBIND:
                f["unbind_by"].append(me)
            elif p.cmd == GENERIC_NACK:
                f["nack_by"].append(me)
    return f


def process(raw_path, out_path, rule, salt, hide_passwords=True, hide_text=True, max_packets=None):
    """Cut a raw capture down to one bind's connections, mask, write it, and return the facts."""
    pcap = read_pcap(raw_path, max_packets)
    conns = connections(pcap)
    kept, other, unknown = select(conns, rule)
    for c, us, them in kept:
        for s in (us, them):
            for p in s.pdus:
                try:
                    if hide_passwords and p.cmd in BINDS:
                        _, _, (a, b), _, _ = bind_fields(p.body)
                        mask(s, p.start + 16 + a, p.start + 16 + b, ord("*"))
                    elif hide_text and p.cmd in MESSAGES:
                        ranges, receipt = message_text_ranges(p.cmd, p.body)
                        if not receipt:
                            for a, b in ranges:
                                mask(s, p.start + 16 + a, p.start + 16 + b, ord("x"))
                except (ValueError, IndexError):
                    continue
    indexes = sorted(pk.index for c, _, _ in kept for pk in c.packets)
    write_pcap(out_path, pcap, indexes)
    return {"packets": len(indexes), "seen_packets": len(pcap.records),
            "connections": [conn_facts(c, us, them, salt) for c, us, them in kept],
            "other_logins": other, "unattributed": unknown,
            "hide_passwords": hide_passwords, "hide_text": hide_text}

