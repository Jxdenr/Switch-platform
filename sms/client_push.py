"""Binds WE make to a client's own SMPP server, to hand them the SMS for their numbers.

Some clients' platforms only take SMS from suppliers who connect to them, so binding to us is
not enough for them. For each enabled ClientSmsc we keep one connection (transceiver or
transmitter), with enquire_link keep-alives and reconnect with back-off, and send their due
messages as submit_sm at up to the connection's messages-per-second. Their submit_sm_resp marks
each message passed on (or failed, retried later with the usual back-off). Anything they send
us on the connection (receipts, replies) is acknowledged so they don't resend it forever.

Runs inside the built-in SMPP server process (`manage.py smpp_server`), next to the deliveries
over clients' own binds to us, so a message is only ever handed out by one process.
"""
import asyncio
import logging
import struct

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from core.codes import smpp_key
from core.environment import blocked_reason, outbound_allowed

from .smpp_server import ascii_sender
from .smpp_server import (BIND_NAMES, BIND_TRX, BIND_TX, DELIVER_SM, ENQUIRE_LINK, GENERIC_NACK, RESP, SUBMIT_SM,
                          UNBIND, PartTracker, _retry, client_parts, delivery_result, delivery_throttled,
                          message_head, pdu)

logger = logging.getLogger("smpp.push")

RESPONSE_TIMEOUT = 30
KEEPALIVE = 30
RELOAD_EVERY = 30
WINDOW = 10  # messages sent before waiting for their answers
RTHROTTLED, RMSGQFUL = 0x58, 0x14
THROTTLE_PAUSE = 1.0  # seconds a link waits after the Client says "slow down"


def build_submits(source, destination, text, ref=1):
    """submit_sm bodies for one SMS to the client (one, or one per part of a long SMS): sender as it
    reached us, recipient = their number."""
    s = ascii_sender(source)
    ton_npi = ((1, 1) if len(s) > 8 else (3, 0)) if s.isdigit() else (5, 0)
    return [message_head(source, destination, coding, esm, ton_npi) + bytes([len(sm)]) + sm
            for coding, esm, sm in client_parts(text, ref)]


def build_submit(source, destination, text):
    return build_submits(source, destination, text)[0]


# ---------- database helpers ----------

@sync_to_async
def load_smscs():
    from crm.models import ClientSmsc
    return {o.pk: o for o in ClientSmsc.objects.filter(enabled=True).select_related("account")}


@sync_to_async
@_retry
def set_status(smsc_id, bound, reason="", code=""):
    from crm.models import ClientSmsc
    from crm.notify import bind_changed
    from monitor.events import changed
    obj = changed("client_smsc", ClientSmsc, smsc_id, bound, reason, code=code,
                  last_error="" if bound else reason[:300])
    if obj:
        bind_changed(obj.account, obj, bound)


@sync_to_async
@_retry
def due_for(smsc_id, exclude, limit):
    from routetests.service import claim
    from .models import Message
    now = timezone.now()
    # Route tests ("Send test SMS" on this client SMSC) go first; their keys are "t<id>" strings.
    out = claim("client-smsc", smsc_id, limit)
    limit -= len(out)
    exclude = [e for e in exclude if isinstance(e, int)]
    from .parts import deliverable, sms_ready
    qs = (Message.objects.filter(client_smsc_id=smsc_id, http_endpoint__isnull=True,
                                  forward_attempts__lt=settings.FORWARD_MAX_ATTEMPTS)
          .filter(Q(status=Message.RECEIVED) | Q(status=Message.FAILED)).filter(deliverable(now)).exclude(pk__in=exclude)
          .filter(sms_ready(now)).order_by("received_at")[:max(limit, 0)])
    for m in qs:
        m.forward_attempts += 1
        m.last_attempt_at = now
        m.save(update_fields=["forward_attempts", "last_attempt_at"])
        out.append((m.pk, m.source, m.destination, m.body))
    return out


# ---------- one connection ----------

class ClientLink:
    def __init__(self, smsc):
        self.smsc = smsc
        self.mode = BIND_TRX if smsc.transceiver else BIND_TX
        self.reader = self.writer = None
        self.seq = 0
        self.pending = {}   # seq -> future (bind, enquire_link)
        self.inflight = {}  # seq -> (message pk, sent at); a long SMS has one entry per part
        self.parts = PartTracker()
        self.up = False
        self.stopping = False
        self.tokens, self.last = float(max(1, smsc.tps)), 0.0
        self.paused_until = 0.0
        self.task = None
        self._tasks = []

    def next_seq(self):
        self.seq = self.seq % 0x7FFFFFFF + 1
        return self.seq

    async def send(self, data):
        self.writer.write(data)
        await self.writer.drain()

    async def request(self, cmd, body=b"", timeout=RESPONSE_TIMEOUT):
        seq = self.next_seq()
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = fut
        await self.send(pdu(cmd, 0, seq, body))
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(seq, None)

    async def run(self):
        delay = 1
        while not self.stopping:
            reason, code = "", ""
            try:
                await self.connect()
                delay = 1
                await self.work()
            except ConnectionRefusedError as e:
                reason, code = f"They refused the connection ({e.strerror or e}).", "net:refused"
            except asyncio.TimeoutError:
                reason, code = "No answer from their server in time.", "net:timeout"
            except (OSError, asyncio.IncompleteReadError, ConnectionError) as e:
                reason = str(e) if isinstance(e, BindRefused) else f"{type(e).__name__}: {e}"
                code = getattr(e, "code", "") or "net:disconnect"
            except asyncio.CancelledError:
                reason = "Stopped: switched off or changed in the portal."
                await self.drop(reason)
                raise
            except Exception as e:  # keep trying whatever happens
                logger.exception("Client link %s crashed", self.smsc)
                reason = str(e)[:200]
            await self.drop(reason or "Connection closed.", code)
            if self.stopping:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def connect(self):
        s = self.smsc
        if not outbound_allowed(s.host):
            raise ConnectionError(blocked_reason(s.host))
        self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(s.host, s.port), 10)
        self._tasks.append(asyncio.get_running_loop().create_task(self.read_loop()))
        body = (s.username.encode() + b"\0" + s.password.encode() + b"\0" + s.system_type.encode() + b"\0"
                + bytes([0x34, 0, 0]) + b"\0")
        status, _ = await self.request(self.mode, body, timeout=10)
        if status != 0:
            raise BindRefused(status)
        self.up = True
        self.last = asyncio.get_running_loop().time()
        await set_status(s.pk, True, f"Bound to their server as {BIND_NAMES[self.mode]}.")
        logger.info("Bound to client %s as %s", s, BIND_NAMES[self.mode])
        self._tasks.append(asyncio.get_running_loop().create_task(self.keep_alive()))

    async def read_loop(self):
        try:
            while True:
                head = await self.reader.readexactly(16)
                length, cmd, status, seq = struct.unpack(">IIII", head)
                if length < 16 or length > 64 * 1024:
                    raise ConnectionError("bad PDU length")
                body = await self.reader.readexactly(length - 16) if length > 16 else b""
                if cmd == SUBMIT_SM | RESP or (cmd == GENERIC_NACK and seq in self.inflight):
                    await self.on_submit_resp(seq, status)
                elif cmd & RESP or cmd == GENERIC_NACK:
                    fut = self.pending.get(seq)
                    if fut and not fut.done():
                        fut.set_result((status, body))
                elif cmd == ENQUIRE_LINK:
                    await self.send(pdu(ENQUIRE_LINK | RESP, 0, seq))
                elif cmd == DELIVER_SM:  # their receipts or replies: we don't use them, just say thanks
                    await self.send(pdu(DELIVER_SM | RESP, 0, seq, b"\0"))
                elif cmd == UNBIND:
                    await self.send(pdu(UNBIND | RESP, 0, seq))
                    raise ConnectionError("They closed the connection (unbind).")
                else:
                    await self.send(pdu(GENERIC_NACK, 0x03, seq))
        except Exception as e:
            self.read_error = e
            if self.writer:
                self.writer.close()

    async def on_submit_resp(self, seq, status):
        entry = self.inflight.pop(seq, None)
        if not entry:
            return
        mid, _ = entry
        slow = status in (RTHROTTLED, RMSGQFUL)
        if slow:
            self.paused_until = asyncio.get_running_loop().time() + THROTTLE_PAUSE
            self.tokens = 0.0
        outcome = self.parts.answer(mid, "ok" if status == 0 else "slow" if slow else "fail")
        if not outcome:
            return  # another part of the same long SMS still to come, or its result already reported
        if status == 0:
            await delivery_result(mid, True, "", smpp_key(0))
        elif slow:
            # Slow down: this link pauses a moment (above) and sends it again, without using up a try.
            await delivery_throttled(mid, smpp_key(status))
        else:
            await delivery_result(mid, False, f"Their server refused it (SMPP error 0x{status:08X}).", smpp_key(status))

    async def keep_alive(self):
        missed = 0
        while self.up:
            await asyncio.sleep(KEEPALIVE)
            try:
                await self.request(ENQUIRE_LINK, timeout=10)
                missed = 0
            except asyncio.TimeoutError:
                missed += 1
                if missed >= 2 and self.writer:
                    self.writer.close()
                    return
            except Exception:
                return

    def has_capacity(self):
        if not self.up or len(self.inflight) >= WINDOW:
            return False
        now = asyncio.get_running_loop().time()
        if now < self.paused_until:
            return False
        tps = float(max(1, self.smsc.tps))
        self.tokens = min(tps, self.tokens + (now - self.last) * tps)
        self.last = now
        return self.tokens >= 1

    async def work(self):
        """Send due messages while the connection lasts."""
        reader = self._tasks[0]
        while not reader.done():
            now = asyncio.get_running_loop().time()
            for s, (mid, sent) in list(self.inflight.items()):
                if now - sent > RESPONSE_TIMEOUT:
                    self.inflight.pop(s)
                    if self.parts.answer(mid, "fail"):
                        await delivery_result(mid, False, "No submit_sm_resp from their server", "net:noresp")
            sent_any = False
            if self.has_capacity():
                room = min(WINDOW - len(self.inflight), int(self.tokens))
                for mid, src, dst, text in await due_for(self.smsc.pk, [m for m, _ in self.inflight.values()], room):
                    bodies = build_submits(src, dst, text, ref=self.next_seq())
                    self.parts.sent(mid, len(bodies))
                    for body in bodies:  # a long SMS: one submit_sm per part, each counted against the TPS
                        seq = self.next_seq()
                        self.inflight[seq] = (mid, asyncio.get_running_loop().time())
                        self.tokens -= 1
                        await self.send(pdu(SUBMIT_SM, 0, seq, body))
                    sent_any = True
            await asyncio.sleep(0.05 if sent_any else 0.5)
        raise getattr(self, "read_error", None) or ConnectionError("Connection closed.")

    async def drop(self, reason, code=""):
        was_up, self.up = self.up, False
        for mid in {mid for mid, _ in self.inflight.values()}:
            await delivery_result(mid, False, "Connection to their server dropped before they confirmed",
                                  "net:disconnect")
        self.inflight.clear()
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("link dropped"))
        self.pending.clear()
        for t in self._tasks:
            if t is not asyncio.current_task():
                t.cancel()
        self._tasks = []
        if self.writer:
            try:
                self.writer.close()
            except Exception:
                pass
        self.writer = None
        await set_status(self.smsc.pk, False, reason, code if was_up or code else "")


class BindRefused(ConnectionError):
    def __init__(self, status):
        self.code = smpp_key(status)
        super().__init__({0x0E: "They refused our login: wrong password (SMPP 0x0E).",
                          0x0F: "They refused our login: unknown System ID (SMPP 0x0F).",
                          0x0D: "They refused our bind (SMPP 0x0D): often our IP 15.235.120.18 isn't "
                                "on their allowed list."}.get(status, f"They refused our bind (SMPP 0x{status:08X})."))


# ---------- all connections ----------

class PushManager:
    """Keeps one ClientLink per enabled client SMSC, restarting a link when its settings change."""

    FIELDS = ("host", "port", "username", "password", "system_type", "transceiver", "tps")

    def __init__(self, reload_every=RELOAD_EVERY):
        self.links = {}
        self.reload_every = reload_every
        self.task = None

    def start(self):
        self.task = asyncio.get_running_loop().create_task(self.loop())

    async def loop(self):
        while True:
            try:
                await self.sync()
            except Exception:
                logger.exception("Could not load client SMSCs")
            await asyncio.sleep(self.reload_every)

    async def sync(self):
        wanted = await load_smscs()
        for pk in list(self.links):
            link = self.links[pk]
            new = wanted.get(pk)
            if new is None or any(getattr(new, f) != getattr(link.smsc, f) for f in self.FIELDS):
                await self.stop_link(pk)
        for pk, smsc in wanted.items():
            if pk not in self.links:
                link = ClientLink(smsc)
                link.task = asyncio.get_running_loop().create_task(link.run())
                self.links[pk] = link

    async def stop_link(self, pk):
        link = self.links.pop(pk)
        link.stopping = True
        link.task.cancel()
        try:
            await link.task
        except (asyncio.CancelledError, Exception):
            pass

    async def stop(self):
        if self.task:
            self.task.cancel()
        for pk in list(self.links):
            await self.stop_link(pk)
