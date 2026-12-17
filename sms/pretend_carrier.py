"""A pretend carrier for `manage.py preflight`: an SMPP server and an HTTP server that behave like a real
Supplier's or Client's platform, so every way of connecting can be run end to end on the test copy and in CI
before a real carrier uses it (docs/connection-lessons.md).

The SMPP side accepts any bind, answers keep-alives, takes submit_sm (answering with its own message id and,
if asked, a DELIVRD receipt as deliver_sm), and can send an SMS (deliver_sm) to whoever is bound to it.
The HTTP side records every request and answers 200.

Runs in background threads so a management command can drive it with plain blocking code.
"""
import asyncio
import http.server
import struct
import threading
import time
from urllib.parse import parse_qs, urlparse

from .smpp_server import cstr, pdu

BIND_RX, BIND_TX, BIND_TRX = 0x01, 0x02, 0x09
SUBMIT_SM, DELIVER_SM, UNBIND, ENQUIRE_LINK = 0x04, 0x05, 0x06, 0x15
RESP = 0x80000000


def deliver_body(source, destination, payload, data_coding=0, esm_class=0):
    return (b"\0" + bytes([1, 1]) + source.encode() + b"\0" + bytes([1, 1]) + destination.encode() + b"\0"
            + bytes([esm_class, 0, 0]) + b"\0\0" + bytes([0, 0, data_coding, 0, len(payload)]) + payload)


def parse_submit_basic(body):
    """(source, destination, data_coding, short_message, registered_delivery) of a submit_sm."""
    _, p = cstr(body, 0)
    p += 2
    src, p = cstr(body, p)
    p += 2
    dst, p = cstr(body, p)
    p += 3  # esm_class, protocol_id, priority
    _, p = cstr(body, p)
    _, p = cstr(body, p)
    reg, _, dc, _, n = body[p:p + 5]
    sm = body[p + 5:p + 5 + n]
    if not n:  # message_payload TLV
        q = p + 5
        while q + 4 <= len(body):
            tag, ln = struct.unpack(">HH", body[q:q + 4])
            if tag == 0x0424:
                sm = body[q + 4:q + 4 + ln]
            q += 4 + ln
    return src, dst, dc, sm, reg


class PretendSmpp:
    def __init__(self, host="0.0.0.0", port=0, receipts=True):
        self.host, self.port, self.receipts = host, port, receipts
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

    async def _session(self, r, w):
        self.sessions.append(w)
        try:
            while True:
                length, cmd, status, seq = struct.unpack(">IIII", await r.readexactly(16))
                body = await r.readexactly(length - 16) if length > 16 else b""
                if cmd in (BIND_RX, BIND_TX, BIND_TRX):
                    sid, p = cstr(body, 0)
                    self.binds.append((cmd, sid))
                    w.write(pdu(cmd | RESP, 0, seq, b"pretend\0"))
                elif cmd == ENQUIRE_LINK:
                    w.write(pdu(cmd | RESP, 0, seq))
                elif cmd == SUBMIT_SM:
                    src, dst, dc, sm, reg = parse_submit_basic(body)
                    self._seq += 1
                    mid = f"P{self._seq}"
                    self.submits.append(dict(source=src, destination=dst, data_coding=dc, payload=sm, id=mid))
                    w.write(pdu(SUBMIT_SM | RESP, 0, seq, mid.encode() + b"\0"))
                    if reg & 1 and self.receipts:
                        stamp = time.strftime("%y%m%d%H%M")
                        text = (f"id:{mid} sub:001 dlvrd:001 submit date:{stamp} done date:{stamp} stat:DELIVRD "
                                f"err:000 text:").encode()
                        self._seq += 1
                        w.write(pdu(DELIVER_SM, 0, self._seq, deliver_body(dst, src, text, 0, 0x04)))
                elif cmd == DELIVER_SM | RESP:
                    self.answered.append((seq, status))
                elif cmd == UNBIND:
                    w.write(pdu(UNBIND | RESP, 0, seq))
                    break
                elif not cmd & RESP:
                    w.write(pdu(0x80000000, 0x03, seq))  # generic_nack
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if w in self.sessions:
                self.sessions.remove(w)
            w.close()

    def send_sms(self, source, destination, text, ucs2=False):
        """deliver_sm to every bound session (as a Supplier's platform sends us an SMS). Returns how many."""
        payload, dc = (text.encode("utf-16-be"), 8) if ucs2 else (text.encode("latin-1"), 0)

        async def go():
            for w in list(self.sessions):
                self._seq += 1
                w.write(pdu(DELIVER_SM, 0, self._seq, deliver_body(source, destination, payload, dc)))
                await w.drain()
            return len(self.sessions)
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(10)


class PretendHttp:
    """Records every request: [{"method", "path", "params"}]; answers 200 "OK"."""

    def __init__(self, host="0.0.0.0", port=0):
        self.requests = []
        rec = self.requests

        class H(http.server.BaseHTTPRequestHandler):
            def _do(self):
                u = urlparse(self.path)
                params = {k: v[0] for k, v in parse_qs(u.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    params.update({k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()})
                rec.append({"method": self.command, "path": u.path, "params": params})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"OK")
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
