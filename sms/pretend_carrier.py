"""A pretend carrier for `manage.py preflight`: an SMPP server and an HTTP server that behave like a real
Supplier's or Client's platform, so every way of connecting can be run end to end on the test copy and in CI
before a real carrier uses it (docs/connection-lessons.md).

The SMPP side takes binds, answers keep-alives, takes submit_sm (answering with its own message id and, if
asked, a DELIVRD receipt as deliver_sm), and can send an SMS (deliver_sm) to whoever is bound to it. It can
also play a broken carrier: refuse every bind, or refuse every SMS with a chosen code.
The HTTP side records every request and answers 200 (or 500 on paths starting /fail).

It reads what it receives on its own, the way a carrier's platform would: its own GSM table, UCS-2, and long
SMS joined from their parts. It never uses the switch's own decoding, so a decoding mistake on our side can't
hide itself by being made twice.

Runs in background threads so a management command can drive it with plain blocking code.
"""
import asyncio
import http.server
import struct
import threading
import time
from urllib.parse import parse_qs, urlparse

BIND_RX, BIND_TX, BIND_TRX = 0x01, 0x02, 0x09
SUBMIT_SM, DELIVER_SM, UNBIND, ENQUIRE_LINK, GENERIC_NACK = 0x04, 0x05, 0x06, 0x15, 0x80000000
RESP = 0x80000000

# GSM 03.38 default alphabet (unpacked, one character per byte), and its escape table.
GSM = ("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
       "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
GSM_EXT = {0x0A: "\f", 0x14: "^", 0x28: "{", 0x29: "}", 0x2F: "\\", 0x3C: "[", 0x3D: "~", 0x3E: "]", 0x40: "|",
           0x65: "€"}


def _pdu(cmd, status, seq, body=b""):
    return struct.pack(">IIII", 16 + len(body), cmd, status, seq) + body


def _cstr(data, pos):
    end = data.index(b"\0", pos)
    return data[pos:end].decode("latin-1"), end + 1


def gsm_decode(raw):
    out, esc = [], False
    for b in raw:
        if esc:
            out.append(GSM_EXT.get(b, "?"))
            esc = False
        elif b == 0x1B:
            esc = True
        else:
            out.append(GSM[b] if b < 128 else "?")
    return "".join(out)


def gsm_encode(text):
    """GSM 03.38, one byte per character (what nearly every SMPP platform sends with data_coding 0)."""
    ext = {v: k for k, v in GSM_EXT.items()}
    out = bytearray()
    for c in text:
        if c in ext:
            out += bytes([0x1B, ext[c]])
        else:
            out.append(GSM.index(c))
    return bytes(out)


def read_text(data_coding, payload):
    if data_coding == 8 or 0xE0 <= data_coding <= 0xEF or (data_coding & 0xCC) == 0x08:
        return payload.decode("utf-16-be", "replace")
    if data_coding in (1, 3):
        return payload.decode("latin-1")
    return gsm_decode(payload)


def split_udh(esm_class, sm):
    """(reference, part, total, text bytes) of one part, or (None, 1, 1, sm) if it isn't one."""
    if esm_class & 0x40 and sm:
        udhl = sm[0]
        head, rest = sm[1:1 + udhl], sm[1 + udhl:]
        i = 0
        while i + 1 < len(head):
            iei, iel = head[i], head[i + 1]
            d = head[i + 2:i + 2 + iel]
            if iei == 0x00 and iel == 3:
                return d[0], d[2], d[1], rest
            if iei == 0x08 and iel == 4:
                return (d[0] << 8) | d[1], d[3], d[2], rest
            i += 2 + iel
        return None, 1, 1, rest
    return None, 1, 1, sm


def message_body(source, destination, payload, data_coding=0, esm_class=0, registered=0, tlvs=b""):
    """submit_sm / deliver_sm body (the two are laid out the same)."""
    return (b"\0" + bytes([1, 1]) + source.encode() + b"\0" + bytes([1, 1]) + destination.encode() + b"\0"
            + bytes([esm_class, 0, 0]) + b"\0\0" + bytes([registered, 0, data_coding, 0, len(payload)]) + payload
            + tlvs)


def parse_message(body):
    """Every field of a submit_sm or deliver_sm we look at, with message_payload and sar_ TLVs read."""
    _, p = _cstr(body, 0)
    p += 2
    src, p = _cstr(body, p)
    p += 2
    dst, p = _cstr(body, p)
    esm = body[p]
    p += 3
    _, p = _cstr(body, p)
    _, p = _cstr(body, p)
    reg, _, dc, _, n = body[p:p + 5]
    sm = body[p + 5:p + 5 + n]
    q, tlv = p + 5 + n, {}
    while q + 4 <= len(body):
        tag, ln = struct.unpack(">HH", body[q:q + 4])
        tlv[tag] = body[q + 4:q + 4 + ln]
        q += 4 + ln
    if not n and 0x0424 in tlv:
        sm = tlv[0x0424]
    ref, num, total, text = split_udh(esm, sm)
    if ref is None and all(t in tlv for t in (0x020C, 0x020E, 0x020F)):
        ref, total, num = (int.from_bytes(tlv[t], "big") for t in (0x020C, 0x020E, 0x020F))
    return dict(source=src, destination=dst, esm_class=esm, registered=reg, data_coding=dc, payload=sm,
                part_ref=ref, part_num=num, part_total=total, text=read_text(dc, text), tlvs=tlv)


def joined(messages):
    """Whole SMS as a phone shows them: parts with the same sender, recipient and reference joined in order.
    Returns [(source, destination, text, [parts])]."""
    out, groups = [], {}
    for m in messages:
        if m["part_ref"] is None or (m["part_total"] or 1) < 2:
            out.append((m["source"], m["destination"], m["text"], [m]))
            continue
        k = (m["source"], m["destination"], m["part_ref"], m["part_total"])
        groups.setdefault(k, {})[m["part_num"]] = m
        g = groups[k]
        if len(g) == m["part_total"]:
            parts = [g[i] for i in range(1, m["part_total"] + 1) if i in g]
            out.append((m["source"], m["destination"], "".join(x["text"] for x in parts), parts))
            del groups[k]
    return out


def long_parts(text, unicode=False, ref=1):
    """A long SMS cut into concatenated parts with an 8-bit-reference UDH, as a sender's platform does:
    [(data_coding, esm_class, short_message)]."""
    if unicode:
        size, dc, enc = 67, 8, (lambda s: s.encode("utf-16-be"))
    else:
        size, dc, enc = 153, 0, gsm_encode
    chunks = [text[i:i + size] for i in range(0, len(text), size)]
    return [(dc, 0x40, bytes([5, 0, 3, ref, len(chunks), i + 1]) + enc(c)) for i, c in enumerate(chunks)]


class PretendSmpp:
    """A carrier's SMPP server. refuse_bind: answer every bind with this status (a carrier that won't let us
    in). submit_status: answer every submit_sm with this status (a route that refuses everything)."""

    def __init__(self, host="0.0.0.0", port=0, receipts=True, refuse_bind=0, submit_status=0, tag="P",
                 throttle_first=0, receipt_first=False):
        """throttle_first: answer the first N submit_sm with 0x58 (slow down) before taking any.
        receipt_first: send the receipt BEFORE the submit_sm_resp, as some busy platforms do."""
        self.host, self.port, self.receipts = host, port, receipts
        self.refuse_bind, self.submit_status, self.tag = refuse_bind, submit_status, tag
        self.throttle_left, self.receipt_first = throttle_first, receipt_first
        self.throttled = 0
        self.binds, self.submits, self.answered = [], [], []
        self.sessions = []
        self.loop = asyncio.new_event_loop()
        self._seq = int(time.time() * 1000) % 10**9  # ids unique across runs, like a real platform's

    def start(self):
        ready = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.server = self.loop.run_until_complete(asyncio.start_server(self._session, self.host, self.port))
            self.port = self.server.sockets[0].getsockname()[1]
            ready.set()
            self.loop.run_forever()
        threading.Thread(target=run, daemon=True).start()
        ready.wait(10)
        return self

    def stop(self):
        async def close():
            self.server.close()
            for w in list(self.sessions):
                w.close()
            await asyncio.sleep(0.1)
        try:
            asyncio.run_coroutine_threadsafe(close(), self.loop).result(5)
        except Exception:  # noqa: BLE001 - stopping anyway
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)

    def next_id(self):
        self._seq += 1
        return f"{self.tag}{self._seq}"

    async def _session(self, r, w):
        bound = False
        try:
            while True:
                length, cmd, status, seq = struct.unpack(">IIII", await r.readexactly(16))
                body = await r.readexactly(length - 16) if length > 16 else b""
                if cmd in (BIND_RX, BIND_TX, BIND_TRX):
                    sid, _ = _cstr(body, 0)
                    self.binds.append((cmd, sid))
                    w.write(_pdu(cmd | RESP, self.refuse_bind, seq, b"pretend\0"))
                    if not self.refuse_bind and not bound:
                        bound = True
                        self.sessions.append(w)
                elif cmd == ENQUIRE_LINK:
                    w.write(_pdu(cmd | RESP, 0, seq))
                elif cmd == SUBMIT_SM and self.throttle_left > 0:
                    self.throttle_left -= 1
                    self.throttled += 1
                    w.write(_pdu(SUBMIT_SM | RESP, 0x58, seq, b"\0"))
                elif cmd == SUBMIT_SM:
                    m = parse_message(body)
                    m["id"] = self.next_id()
                    m["status"] = self.submit_status
                    self.submits.append(m)
                    resp = _pdu(SUBMIT_SM | RESP, self.submit_status, seq,
                                (m["id"] if not self.submit_status else "").encode() + b"\0")
                    receipt = b""
                    if m["registered"] & 1 and self.receipts and not self.submit_status:
                        stamp = time.strftime("%y%m%d%H%M")
                        text = (f"id:{m['id']} sub:001 dlvrd:001 submit date:{stamp} done date:{stamp} stat:DELIVRD "
                                f"err:000 text:").encode()
                        tlvs = struct.pack(">HH", 0x001E, len(m["id"]) + 1) + m["id"].encode() + b"\0" + \
                            struct.pack(">HHB", 0x0427, 1, 2)
                        self._seq += 1
                        receipt = _pdu(DELIVER_SM, 0, self._seq,
                                       message_body(m["destination"], m["source"], text, 0, 0x04, tlvs=tlvs))
                    w.write(receipt + resp if self.receipt_first else resp + receipt)
                elif cmd == DELIVER_SM | RESP:
                    self.answered.append((seq, status))
                elif cmd == UNBIND:
                    w.write(_pdu(UNBIND | RESP, 0, seq))
                    break
                elif not cmd & RESP:
                    w.write(_pdu(GENERIC_NACK, 0x03, seq))
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if w in self.sessions:
                self.sessions.remove(w)
            w.close()

    def received(self):
        """Whole SMS this server was given (submit_sm), parts joined: [(source, destination, text, parts)]."""
        return joined(list(self.submits))

    def send(self, source, destination, parts):
        """deliver_sm to every bound session, one per (data_coding, esm_class, short_message) part, as a
        Supplier's platform sends us an SMS (or a handset's reply). Returns how many sessions got it."""
        async def go():
            for w in list(self.sessions):
                for dc, esm, sm in parts:
                    self._seq += 1
                    w.write(_pdu(DELIVER_SM, 0, self._seq, message_body(source, destination, sm, dc, esm)))
                await w.drain()
            return len(self.sessions)
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(10)


class PretendHttp:
    """Records every request: [{"method", "path", "params"}]; answers 200 "OK", or 500 on /fail paths."""

    def __init__(self, host="0.0.0.0", port=0, slow_first=0):
        """slow_first: answer the first N requests to /slow paths 429 "Too Many Requests"."""
        self.requests = []
        rec = self.requests
        state = self.state = {"slow_left": slow_first, "slowed": 0}

        class H(http.server.BaseHTTPRequestHandler):
            def _do(self):
                u = urlparse(self.path)
                params = {k: v[0] for k, v in parse_qs(u.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                if raw and "json" in (self.headers.get("Content-Type") or ""):
                    import json
                    try:
                        params.update({k: str(v) for k, v in json.loads(raw).items()})
                    except (ValueError, AttributeError):
                        pass
                elif raw:
                    params.update({k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()})
                rec.append({"method": self.command, "path": u.path, "params": params})
                fail = u.path.startswith("/fail")
                slow = u.path.startswith("/slow") and state["slow_left"] > 0
                if slow:
                    state["slow_left"] -= 1
                    state["slowed"] += 1
                    rec.pop()  # not taken
                code = 429 if slow else 500 if fail else 200
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b"OK" if code == 200 else b"no")
            do_GET = do_POST = _do

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer((host, port), H)
        self.port = self.httpd.server_address[1]

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.httpd.shutdown()


def body_is_receipt(body):
    try:
        return bool(parse_message(body)["esm_class"] & 0x04)
    except (ValueError, IndexError):
        return False


class PretendBinder:
    """A carrier's platform binding TO us (a Supplier sending, a Client receiving, a sender of wholesale
    traffic). Plain socket and a reader thread: every deliver_sm is recorded and answered 0x00 (or
    `deliver_status`), every submit_sm gets its submit_sm_resp back through submit()."""

    def __init__(self, host, port, system_id, password, mode=BIND_TRX, deliver_status=0, timeout=15,
                 throttle_first=0):
        import socket
        self.sock = socket.create_connection((host, port), timeout)
        self.sock.settimeout(None)
        self.delivered, self.resps, self.lock = [], {}, threading.Lock()
        self.deliver_status, self.seq, self.closed = deliver_status, 0, False
        self.throttle_left, self.throttled = throttle_first, 0  # answer the first N SMS 0x58 "slow down"
        self.cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()
        status, _ = self.request(mode, system_id.encode() + b"\0" + password.encode() + b"\0\0" + bytes([0x34, 0, 0]) + b"\0",
                                 timeout)
        self.bind_status = status

    def _recv(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def _read(self):
        try:
            while True:
                length, cmd, status, seq = struct.unpack(">IIII", self._recv(16))
                body = self._recv(length - 16) if length > 16 else b""
                if cmd & RESP:
                    with self.cond:
                        self.resps[seq] = (status, body)
                        self.cond.notify_all()
                elif cmd == DELIVER_SM and self.throttle_left > 0 and not body_is_receipt(body):
                    self.throttle_left -= 1
                    self.throttled += 1
                    self._write(_pdu(DELIVER_SM | RESP, 0x58, seq, b"\0"))
                elif cmd == DELIVER_SM:
                    m = parse_message(body)
                    m["at"] = time.time()
                    self.delivered.append(m)
                    self._write(_pdu(DELIVER_SM | RESP, self.deliver_status, seq, b"\0"))
                elif cmd == ENQUIRE_LINK:
                    self._write(_pdu(ENQUIRE_LINK | RESP, 0, seq))
                elif cmd == UNBIND:
                    self._write(_pdu(UNBIND | RESP, 0, seq))
                    break
        except (OSError, ConnectionError, struct.error):
            pass
        self.closed = True

    def _write(self, data):
        with self.lock:
            self.sock.sendall(data)

    def request(self, cmd, body, timeout=15):
        with self.lock:
            self.seq += 1
            seq = self.seq
            self.sock.sendall(_pdu(cmd, 0, seq, body))
        deadline = time.time() + timeout
        with self.cond:
            while seq not in self.resps and time.time() < deadline and not self.closed:
                self.cond.wait(0.2)
            return self.resps.pop(seq, (None, b""))

    def submit(self, source, destination, parts, registered=1):
        """One submit_sm per (data_coding, esm_class, short_message) part. Returns [(status, message id)]."""
        out = []
        for dc, esm, sm in parts:
            status, body = self.request(SUBMIT_SM, message_body(source, destination, sm, dc, esm, registered))
            out.append((status, body.split(b"\0")[0].decode("latin-1") if body else ""))
        return out

    def receipts(self):
        """{receipted message id: stat word} from the delivery receipts received."""
        import re
        out = {}
        for m in self.delivered:
            if not m["esm_class"] & 0x04:
                continue
            rid = m["tlvs"].get(0x001E, b"").rstrip(b"\0").decode("latin-1")
            text = m["payload"].decode("latin-1", "replace")
            rid = rid or (re.search(r"id:(\S+)", text) or [None, ""])[1]
            stat = (re.search(r"stat:(\w+)", text) or [None, "?"])[1]
            out[rid] = stat
        return out

    def messages(self):
        """Whole SMS (not receipts) received, parts joined: [(source, destination, text, parts)]."""
        return joined([m for m in self.delivered if not m["esm_class"] & 0x04])

    def close(self):
        try:
            self.request(UNBIND, b"", 3)
            self.sock.close()
        except OSError:
            pass
