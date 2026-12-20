"""The vendor side: we bind out to each vendor's SMSC, send queued messages, fail over when a
vendor refuses, and take in the vendors' receipts.

Run exactly one copy: `manage.py wholesale_router`. It
  * keeps one link per enabled vendor bind (or two for transmitter + receiver binds), with
    enquire_link keep-alives and reconnect with back-off,
  * sends each queued message to the best vendor that is up and under its TPS and window,
  * on a refusal or no answer, moves on to the next vendor (throttling retries the same one),
  * matches receipts to our messages and queues them for the customer,
  * every minute marks unanswered messages UNKNOWN after the receipt timeout.
"""
import asyncio
import logging
import re
import struct
from concurrent.futures.process import BrokenProcessPool

from core.dbpool import DbPool
from django.conf import settings
from django.db import DatabaseError, InterfaceError
from django.db.models import Q
from django.utils import timezone

from core.codes import explain, smpp_key
from core.environment import blocked_reason, outbound_allowed
from sms.smpp_server import cstr, pdu
from . import engine, pdu as wpdu
from .models import Customer, OutboundMessage as M, VendorBind

logger = logging.getLogger("wholesale.router")

BIND_RX, BIND_TX, BIND_TRX = 0x01, 0x02, 0x09
SUBMIT_SM, DELIVER_SM, UNBIND, ENQUIRE_LINK, GENERIC_NACK, RESP = 0x04, 0x05, 0x06, 0x15, 0x80000000, 0x80000000
RTHROTTLED, RMSGQFUL = 0x58, 0x14
RETRY_SAME = {RTHROTTLED, RMSGQFUL}
SUBMIT_TIMEOUT = 30
KEEPALIVE = 30
RECEIPTS_AT_ONCE = 50   # receipts per link being stored at the same time; more waits (and slows the Client down)
PLAN_SECONDS = 5        # a waiting message's route plan is kept this long before being worked out again
HOLD_SECONDS = 1        # a message nobody can take right now steps aside this long, so others behind it go
BATCH = 500             # queued messages read per round
PER_CUSTOMER = 200      # at most this many of them from one customer


class Link:
    """One SMPP connection to a vendor."""

    def __init__(self, router, bind: VendorBind, mode):
        self.router, self.bind, self.mode = router, bind, mode
        self.reader = self.writer = None
        self.seq = 0
        self.pending = {}  # seq -> future
        self.up = False
        self.reserving = 0
        self.tokens, self.last = float(bind.tps), 0.0
        self.task = None
        self.stopping = False
        self.receipt_slots = asyncio.Semaphore(RECEIPTS_AT_ONCE)

    @property
    def can_send(self):
        return self.up and self.mode in (BIND_TX, BIND_TRX)

    def has_capacity(self):
        if not self.can_send or len(self.pending) + self.reserving >= max(1, self.bind.window):
            return False
        now = asyncio.get_running_loop().time()
        self.tokens = min(float(self.bind.tps), self.tokens + (now - self.last) * self.bind.tps)
        self.last = now
        return self.tokens >= 1 + self.reserving

    def next_seq(self):
        self.seq = self.seq % 0x7FFFFFFF + 1
        return self.seq

    async def send(self, data):
        self.writer.write(data)
        await self.writer.drain()

    async def request(self, cmd, body=b"", timeout=SUBMIT_TIMEOUT):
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
            try:
                await self.connect()
                delay = 1
                await self.read_loop()
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError) as e:
                await set_status(self.bind.pk, False, f"{type(e).__name__}: {e}"[:200])
            except Exception as e:  # keep the link alive whatever happens
                logger.exception("Vendor link %s crashed", self.bind)
                await set_status(self.bind.pk, False, str(e)[:200])
            self.drop()
            if self.stopping:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def connect(self):
        if not outbound_allowed(self.bind.host):
            raise ConnectionError(blocked_reason(self.bind.host))
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.bind.host, self.bind.port), 10)
        reader_task = asyncio.get_running_loop().create_task(self.read_loop())
        self._reader_task = reader_task
        body = (self.bind.username.encode() + b"\0" + self.bind.password.encode() + b"\0"
                + self.bind.system_type.encode() + b"\0" + bytes([0x34, 0, 0]) + b"\0")
        status, _ = await self.request(self.mode, body, timeout=10)
        if status != 0:
            raise ConnectionError(f"bind refused 0x{status:02X}")
        self.up = True
        self.tokens = float(self.bind.tps)
        self.last = asyncio.get_running_loop().time()
        await set_status(self.bind.pk, True, "")
        logger.info("Bound to vendor %s (%s)", self.bind, {1: "rx", 2: "tx", 9: "trx"}[self.mode])
        self.keepalive = asyncio.get_running_loop().create_task(self.keep_alive())

    async def read_loop(self):
        if getattr(self, "_reader_task", None) and asyncio.current_task() is not self._reader_task:
            await self._reader_task  # the reader started in connect() does the reading
            return
        while True:
            head = await self.reader.readexactly(16)
            length, cmd, status, seq = struct.unpack(">IIII", head)
            if length < 16 or length > 64 * 1024:
                raise ConnectionError("bad PDU length")
            body = await self.reader.readexactly(length - 16) if length > 16 else b""
            if cmd & RESP or cmd == GENERIC_NACK:
                fut = self.pending.get(seq)
                if fut and not fut.done():
                    fut.set_result((status, body))
            elif cmd == ENQUIRE_LINK:
                await self.send(pdu(ENQUIRE_LINK | RESP, 0, seq))
            elif cmd == DELIVER_SM:
                # Stored in the background, so submit_sm_resps on the same link are never held up behind
                # receipts. Each receipt is acknowledged once it's stored. When too many are being stored,
                # we stop reading until some finish, which slows the Client's receipts, not anything else.
                await self.receipt_slots.acquire()
                asyncio.get_running_loop().create_task(self.on_deliver(seq, body))
            elif cmd == UNBIND:
                await self.send(pdu(UNBIND | RESP, 0, seq))
                raise ConnectionError("vendor unbound")
            else:
                await self.send(pdu(GENERIC_NACK, 0x03, seq))

    async def on_deliver(self, seq, body):
        try:
            await self._on_deliver(seq, body)
        finally:
            self.receipt_slots.release()

    async def _store_with_backoff(self, receipt):
        # Keep the initial receipt in its bounded slot while PostgreSQL restarts.
        # A False result means the submit response may still be in flight.
        for delay in (0.25, 0.5, 1, 2, 4, 4, 4, 4):
            try:
                return await store_receipt(self.bind.account_id, self.bind.pk, receipt)
            except (DatabaseError, InterfaceError, BrokenProcessPool):
                await asyncio.sleep(delay)
        return await store_receipt(self.bind.account_id, self.bind.pk, receipt)

    async def _on_deliver(self, seq, body):
        writer = self.writer
        status = 0
        try:
            esm, sm, tlvs = wpdu.parse_deliver(body)
            is_receipt = wpdu.is_receipt(esm, sm, tlvs)
            fields = wpdu.parse_receipt(esm, sm, tlvs) if is_receipt else wpdu.parse_mo(body)
        except Exception:
            logger.exception("Bad deliver_sm from vendor %s", self.bind)
        else:
            try:
                if is_receipt:
                    if not await self._store_with_backoff(fields):
                        asyncio.get_running_loop().create_task(self.retry_receipt(fields))
                else:
                    await store_reply(self.bind.account_id, self.bind.pk, fields)
            except Exception as exc:
                # A parsed PDU that failed to persist must be retried. Exception
                # details may include the message, so log only the error class.
                status = 0x08  # ESME_RSYSERR
                logger.error("Could not store deliver_sm on Client bind %s portal %s (%s)",
                             self.bind.pk, getattr(self.bind, "tenant_id", None), type(exc).__name__)
        # Sequence numbers only belong to the connection that sent the PDU.
        if writer and self.writer is writer:
            await self.send(pdu(DELIVER_SM | RESP, status, seq, b"\0"))

    async def retry_receipt(self, receipt, tries=10, wait=3.0):
        """A receipt can beat our own record of the vendor's message ID. Try again for ~30s."""
        for _ in range(tries):
            await asyncio.sleep(wait)
            if await self._store_with_backoff(receipt):
                return
        await unmatched(self.bind.pk, receipt["id"])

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

    async def submit(self, body):
        self.tokens -= 1
        return await self.request(SUBMIT_SM, body)

    def drop(self):
        self.up = False
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("link dropped"))
        self.pending.clear()
        for t in (getattr(self, "keepalive", None), getattr(self, "_reader_task", None)):
            if t and t is not asyncio.current_task():
                t.cancel()
        self._reader_task = None
        if self.writer:
            try:
                self.writer.close()
            except Exception:
                pass
        self.writer = None


# ---------- database helpers ----------

def _set_status(bind_id, bound, error):
    from monitor.events import changed
    reason = "Bound." if bound else (_explain(error) or "Connection dropped.")
    m = re.search(r"bind refused 0x([0-9A-Fa-f]+)", error or "")
    code = f"smpp:0x{int(m.group(1), 16):02X}" if m else ""
    b = changed("vendor_bind", VendorBind, bind_id, bound, reason, code=code,
                **({"last_error": error} if error or bound else {}))
    if b:
        from crm.notify import bind_changed
        bind_changed(b.account, b, bound, error)


def _explain(error):
    """The router's raw error, with a plain-English start."""
    e = error or ""
    if "bind refused" in e:
        m = re.search(r"0x([0-9A-Fa-f]+)", e)
        if m:
            from core.codes import explain
            c = explain(f"smpp:0x{int(m.group(1), 16):02X}")
            return f"The vendor refused our login: {c.label}. {c.meaning}"
        return f"The vendor refused our login ({e}). Check the System ID, password and that our IP is whitelisted."
    if "TimeoutError" in e:
        return f"No answer from the vendor in time ({e}). Their SMSC or the network may be down."
    if "ConnectionRefused" in e:
        return f"The vendor's server refused the connection ({e}). Wrong port, or their SMSC is down."
    if "IncompleteRead" in e or "link dropped" in e or "ConnectionReset" in e:
        return f"The connection closed ({e}). The vendor or the network dropped it."
    return e


def _store_receipt(vendor_id, bind_id, receipt):
    from routetests.service import receipt as test_receipt
    return engine.vendor_receipt(vendor_id, bind_id, receipt) or test_receipt(bind_id, receipt)


def _store_reply(vendor_id, bind_id, fields):
    return engine.vendor_reply(vendor_id, bind_id, fields)


def _unmatched(bind_id, dlr_id):
    engine.count_unmatched(bind_id, dlr_id)


def _load_binds():
    return list(VendorBind.objects.filter(enabled=True, account__wholesale_vendor__enabled=True))


def _due_messages(exclude, limit=BATCH, per_customer=PER_CUSTOMER):
    """The next queued messages, oldest first, but at most `per_customer` from any one customer, so one
    customer's flood (say 10,000 waiting for a busy Client) never hides another customer's SMS behind it."""
    from django.db.models import F, Window
    from django.db.models.functions import RowNumber
    now = timezone.now()
    return list(M.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now),
                                 status=M.QUEUED, test=False, next_attempt_at__lte=now).exclude(pk__in=exclude)
                .annotate(turn=Window(RowNumber(), partition_by=[F("customer_id")], order_by=F("next_attempt_at").asc()))
                .filter(turn__lte=per_customer).order_by("next_attempt_at")[:limit])


def _plan_for(msg):
    """Vendors to try for this message, best first, skipping ones that already refused it."""
    return _plan_batch([msg])[0]


def _plan_batch(msgs):
    """Route plans for many messages at once. Messages from one customer to one network with the same
    vendors already tried share one plan, so a busy batch costs a few queries, not a few per message.
    Each plan is worked out inside the message's own portal, so only that portal's Clients are used.
    Parts of one long message stay on the vendor that took the first part."""
    customers, shared, out = {}, {}, []
    for msg in msgs:
        try:
            out.append(_plan_one(msg, customers, shared))
        except Exception as e:
            # One message we can't plan (its customer's settings deleted, bad data...) must not stop the
            # rest of the batch: it is refused on its own (see dispatch_once).
            logger.exception("Couldn't plan a route for %s", msg.message_id)
            out.append(PlanError(type(e).__name__))
    return out


class PlanError:
    def __init__(self, name):
        self.name = name


def _plan_one(msg, customers, shared):
    from core.tenancy import use_tenant
    with use_tenant(msg.tenant_id):
        if msg.customer_id not in customers:
            customers[msg.customer_id] = (Customer.objects.select_related("route_plan")
                                          .filter(account_id=msg.customer_id).first())
        customer = customers[msg.customer_id]
        if customer is None:
            return []
        tried = tuple(sorted(engine.tried_vendors(msg)))
        key = (msg.customer_id, msg.country_id, msg.network_id, msg.sell_rate, tried)
        split = customer.route_plan and customer.route_plan.mode == "split"
        if key not in shared:
            shared[key] = engine.candidates(customer, msg.country_id, msg.network_id, msg.sell_rate,
                                            exclude=tried, rank=not split)
        cands = [engine.Candidate(**vars(c)) for c in shared[key]]
        if split:  # a fresh draw per message, or a 70/30 split would send a whole batch one way
            cands = engine.rank_candidates(customer, cands, msg.country_id)
        if msg.part_ref is not None:
            sibling = (M.objects.filter(customer_id=msg.customer_id, destination=msg.destination,
                                        source=msg.source, part_ref=msg.part_ref, vendor__isnull=False,
                                        created_at__gte=msg.created_at - timezone.timedelta(minutes=10))
                       .exclude(pk=msg.pk).values_list("vendor_id", flat=True).first())
            if sibling:
                cands.sort(key=lambda c: c.vendor_id != sibling)
        return cands


def _claim_submit(pk):
    """Reserve the queued row through the SMPP response window, including across restarts."""
    now = timezone.now()
    return bool(M.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now),
                                 pk=pk, status=M.QUEUED, test=False, next_attempt_at__lte=now).update(
        next_attempt_at=now + timezone.timedelta(seconds=SUBMIT_TIMEOUT + 10)))


def _expire_reserved(pk):
    from django.db import transaction
    with transaction.atomic():
        msg = M.objects.select_for_update().filter(pk=pk, status=M.QUEUED, test=False,
                                                  expires_at__lt=timezone.now() + timezone.timedelta(milliseconds=100)).first()
        if msg:
            engine.reject(msg, "SMPP validity period expired", stat="EXPIRED")


def _hold(pks, seconds=HOLD_SECONDS):
    """Messages nobody could take this round step to the back of the queue for a moment, so the next round
    reads the messages behind them (a busy Client must never hold up another customer's traffic)."""
    now = timezone.now()
    # Never shorten an active submit reservation or postpone an expired queue entry.
    M.objects.filter(pk__in=pks, status=M.QUEUED, next_attempt_at__lte=now,
                     created_at__gte=now - timezone.timedelta(seconds=settings.WHOLESALE_QUEUE_TIMEOUT)).update(
        next_attempt_at=now + timezone.timedelta(seconds=seconds))


def _give_up(msg_pk, reason):
    engine.reject(M.objects.get(pk=msg_pk), reason, stat="UNDELIV")


def _accepted(msg_pk, vendor_id, bind_id, vendor_msg_id, buy):
    engine.vendor_accepted(msg_pk, vendor_id, bind_id, vendor_msg_id, buy)


def _failed(msg_pk, vendor_id, bind_id, error, retry_same=False, code=""):
    engine.vendor_failed(msg_pk, vendor_id, bind_id, error, retry_same, code)


def _silent(msg_pk, vendor_id, bind_id, error, code, buy):
    engine.vendor_silent(msg_pk, vendor_id, bind_id, error, code, buy)


def _due_tests():
    from routetests.service import due_outbound
    return due_outbound()


def _claim_test(pk):
    from routetests.models import RouteTest as T
    if not T.unscoped.filter(pk=pk, state=T.QUEUED).update(state=T.SENT, sent_at=timezone.now()):
        return None
    return T.unscoped.get(pk=pk)


def _test_answered(key, ok, note, code, remote_id=""):
    from routetests.service import answered
    answered(key, ok, note, code, remote_id)


def _test_failed(pk, code, note):
    from routetests.service import failed
    failed(pk, code, note)


def _sweep():
    return engine.expire_unanswered()


# Every helper above runs through DB: in the router's pool of database processes when it has one
# (WHOLESALE_ROUTER_DB_PROCESSES), otherwise on the usual helper thread.
DB = DbPool(0)


def _via_db(fn):
    async def run(*a, **k):
        return await DB.run(fn, *a, **k)
    run.__name__ = fn.__name__.lstrip("_")
    return run


set_status = _via_db(_set_status)
store_receipt = _via_db(_store_receipt)
store_reply = _via_db(_store_reply)
unmatched = _via_db(_unmatched)
load_binds = _via_db(_load_binds)
due_messages = _via_db(_due_messages)
plan_for = _via_db(_plan_for)
plan_batch = _via_db(_plan_batch)
claim_submit = _via_db(_claim_submit)
expire_reserved = _via_db(_expire_reserved)
hold = _via_db(_hold)
give_up = _via_db(_give_up)
accepted = _via_db(_accepted)
failed = _via_db(_failed)
silent = _via_db(_silent)
due_tests = _via_db(_due_tests)
claim_test = _via_db(_claim_test)
test_answered = _via_db(_test_answered)
test_failed = _via_db(_test_failed)
sweep = _via_db(_sweep)


class Router:
    def __init__(self, poll=0.2, reload_every=30, db_processes=0):
        self.links = {}  # (bind id, mode) -> Link
        self.inflight = set()
        self.plans = {}  # message pk -> (keep until, attempts so far, route plan)
        self.poll, self.reload_every = poll, reload_every
        self.db_processes = db_processes

    async def start(self):
        global DB
        if self.db_processes:
            DB = DbPool(self.db_processes)
            await DB.warm_up()
            logger.info("Router database work runs in %s processes", self.db_processes)
        self.tasks = [asyncio.get_running_loop().create_task(t) for t in
                      (self.manage_links(), self.dispatch_loop(), self.sweep_loop())]

    async def stop(self):
        global DB
        for t in self.tasks:
            t.cancel()
        if DB.pool:
            DB.close()
            DB = DbPool(0)
        for link in self.links.values():
            link.stopping = True
            link.drop()
            if link.task:
                link.task.cancel()

    async def manage_links(self):
        while True:
            try:
                binds = {b.pk: b for b in await load_binds()}
                wanted = set()
                for b in binds.values():
                    modes = [BIND_TRX] if b.bind_mode == VendorBind.TRX else [BIND_TX, BIND_RX]
                    for mode in modes:
                        key = (b.pk, mode)
                        wanted.add(key)
                        link = self.links.get(key)
                        if link and _changed(link.bind, b):
                            link.stopping = True
                            link.drop()
                            link.task.cancel()
                            link = None
                        if not link:
                            link = self.links[key] = Link(self, b, mode)
                            link.task = asyncio.get_running_loop().create_task(link.run())
                        else:
                            link.bind.tps, link.bind.window = b.tps, b.window
                for key in set(self.links) - wanted:
                    link = self.links.pop(key)
                    link.stopping = True
                    link.drop()
                    link.task.cancel()
                    await set_status(key[0], False, "")
            except Exception:
                logger.exception("Reloading vendor binds failed")
            await asyncio.sleep(self.reload_every)

    def link_for(self, vendor_id):
        for link in self.links.values():
            if link.bind.account_id == vendor_id and link.has_capacity():
                return link
        return None

    def vendor_up(self, vendor_id):
        return any(link.can_send and link.bind.account_id == vendor_id for link in self.links.values())

    async def dispatch_loop(self):
        from core.dbhealth import aheal
        while True:
            try:
                await aheal()  # reconnect after a database restart (otherwise stuck until we restart)
            except Exception:
                logger.exception("Database check failed")
            try:
                await self.dispatch_tests()  # route tests first: one person is waiting on each
            except Exception:
                logger.exception("Route test dispatch failed")
            try:
                await self.dispatch_once()
            except Exception:
                logger.exception("Dispatch failed")
            await asyncio.sleep(self.poll)

    async def dispatch_once(self):
        msgs = await due_messages(list(self.inflight))
        if not msgs:
            return
        plans = await self.plans_for(msgs)
        held = []
        for msg, cands in zip(msgs, plans):
            if isinstance(cands, PlanError):
                self.plans.pop(msg.pk, None)
                try:
                    await give_up(msg.pk, f"Couldn't work out a route: {cands.name}")
                except Exception:
                    logger.exception("Couldn't refuse %s either", msg.message_id)
                continue
            if not cands:
                self.plans.pop(msg.pk, None)
                await give_up(msg.pk, "No route left: every vendor refused it or none is available")
                continue
            waited = (timezone.now() - msg.created_at).total_seconds()
            for c in cands:
                link = self.link_for(c.vendor_id)
                if link:
                    self.inflight.add(msg.pk)
                    self.plans.pop(msg.pk, None)
                    asyncio.get_running_loop().create_task(self.send(link, msg, c))
                    break
                if self.vendor_up(c.vendor_id) and waited < settings.WHOLESALE_BUSY_WAIT_SECONDS:
                    # The better vendor is up but at its speed limit or window: wait a moment for it
                    # rather than spilling onto a dearer or worse vendor. A vendor that is down is skipped.
                    held.append(msg.pk)
                    break
            else:
                held.append(msg.pk)  # nobody has capacity right now: it stays queued until the queue timeout
        if held and len(msgs) >= BATCH // 2:
            # Lots waiting: step them aside so the next round reaches the messages behind them.
            await hold(held)

    async def plans_for(self, msgs):
        """Route plans, kept a few seconds for messages that wait (they'd be worked out again every round),
        worked out in parallel chunks when the router has database processes."""
        now = asyncio.get_running_loop().time()
        for pk in [pk for pk, (until, _, _) in self.plans.items() if until < now]:
            del self.plans[pk]
        need = [m for m in msgs if not (m.pk in self.plans and self.plans[m.pk][1] == len(getattr(m, "tried", ())))]
        if need:
            n = max(1, DB.workers)
            size = max(10, -(-len(need) // n))
            chunks = [need[i:i + size] for i in range(0, len(need), size)]
            results = await asyncio.gather(*(plan_batch(c) for c in chunks))
            for chunk, plans in zip(chunks, results):
                for m, cands in zip(chunk, plans):
                    self.plans[m.pk] = (now + PLAN_SECONDS, len(getattr(m, "tried", ())), cands)
        return [self.plans[m.pk][2] for m in msgs]

    async def send(self, link, msg, cand):
        b = link.bind
        ton, npi = wpdu.auto_ton(msg.source)
        if b.src_ton is not None:
            ton = b.src_ton
        if b.src_npi is not None:
            npi = b.src_npi
        sar = None
        if msg.part_ref is not None and msg.part_num and msg.part_total and not msg.esm_class & wpdu.ESM_UDHI:
            sar = (msg.part_ref, msg.part_num, msg.part_total)  # the customer used sar_ TLVs: keep them
        reserved = False
        if not link.has_capacity():
            self.inflight.discard(msg.pk)
            return
        link.reserving += 1
        try:
            reserved = await claim_submit(msg.pk)
        finally:
            link.reserving -= 1
            if not reserved:
                self.inflight.discard(msg.pk)
        if not reserved:
            return
        try:
            # Planning and the atomic reservation may have consumed the remaining lifetime.
            validity = wpdu.remaining_validity(getattr(msg, "expires_at", None), timezone.now())
            if validity is None:
                await expire_reserved(msg.pk)
                return
            body = wpdu.submit_sm(msg.source, ton, npi, msg.destination, msg.esm_class, msg.data_coding,
                                  bytes(msg.payload), registered=1, sar=sar, validity=validity)
            status, resp = await link.submit(body)
            if status == 0:
                vendor_id, _ = cstr(resp, 0) if resp else ("", 0)
                await accepted(msg.pk, b.account_id, b.pk, vendor_id, cand.buy_rate)
            else:
                await failed(msg.pk, b.account_id, b.pk, f"Vendor refused {explain(smpp_key(status)).label}",
                             status in RETRY_SAME, smpp_key(status))
        except (asyncio.TimeoutError, ConnectionError) as e:
            # No answer: the vendor may or may not have it. The customer chooses between failing over
            # (risks a duplicate) and an honest UNKNOWN receipt (risks a lost message).
            await silent(msg.pk, b.account_id, b.pk, f"No answer from vendor ({type(e).__name__})",
                         "net:noresp" if isinstance(e, asyncio.TimeoutError) else "net:disconnect", cand.buy_rate)
        except Exception as e:
            logger.exception("Sending %s to %s failed", msg.message_id, b)
            await failed(msg.pk, b.account_id, b.pk, str(e)[:100])
        finally:
            self.inflight.discard(msg.pk)

    async def dispatch_tests(self):
        """Route tests ("Send test SMS" on one client bind): one message on exactly that bind, no failover."""
        for pk, bind_id, created in await due_tests():
            links = [l for l in self.links.values() if l.bind.pk == bind_id and l.can_send]
            link = next((l for l in links if l.has_capacity()), None)
            if not link:
                if not links and (timezone.now() - created).total_seconds() > 10:
                    await test_failed(pk, "net:down", "Not sent: this bind wasn't connected. Check Bind status, "
                                                      "or capture the bind to see why.")
                continue
            t = await claim_test(pk)
            if t:
                asyncio.get_running_loop().create_task(self.send_test(link, t))

    async def send_test(self, link, t):
        from sms.smpp_server import encode_text
        b, key = link.bind, f"t{t.pk}"
        ton, npi = wpdu.auto_ton(t.source)
        if b.src_ton is not None:
            ton = b.src_ton
        if b.src_npi is not None:
            npi = b.src_npi
        coding, payload = encode_text(t.text)
        body = wpdu.submit_sm(t.source, ton, npi, t.destination.lstrip("+"), 0, coding, payload, registered=1)
        try:
            status, resp = await link.submit(body)
            if status == 0:
                remote, _ = cstr(resp, 0) if resp else ("", 0)
                await test_answered(key, True, "", smpp_key(0), remote)
            else:
                await test_answered(key, False, f"They refused it: {explain(smpp_key(status)).label}",
                                    smpp_key(status))
        except asyncio.TimeoutError:
            await test_answered(key, False, "No submit_sm_resp from them in time.", "net:noresp")
        except ConnectionError:
            await test_answered(key, False, "The bind dropped before they answered.", "net:disconnect")
        except Exception as e:
            logger.exception("Route test %s on %s failed", t.pk, b)
            await test_answered(key, False, str(e)[:200], "")

    async def sweep_loop(self):
        while True:
            try:
                n = await sweep()
                if n:
                    logger.info("Closed %s messages with no receipt / no route in time", n)
            except Exception:
                logger.exception("Sweep failed")
            await asyncio.sleep(60)


def _changed(old, new):
    return any(getattr(old, f) != getattr(new, f) for f in
               ("host", "port", "username", "password", "system_type", "bind_mode", "src_ton", "src_npi"))
