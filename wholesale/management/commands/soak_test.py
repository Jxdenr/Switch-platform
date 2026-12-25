"""Stability (soak) test: a constant wholesale stream must survive spikes and misbehaving partners.

Test and local copies only (refuses on live). Nothing leaves the server: every Supplier and Client here is
pretend, run inside this command, and talks to this copy's real SMPP server and router.

What runs the whole time
  * "Stream": a Supplier sending a constant wholesale stream (the traffic that must never break), in portal
    "Soak test A".
  * "Neighbour": a Supplier in another portal ("Soak test B") with its own Client route. It shares the server
    and nothing else, so anything that hurts it was caused by somebody else.

Phases, one after another (each --phase seconds):
  baseline      only the two streams; sets the latency every later phase is compared with
  spike         another Supplier in portal A ("Spiker") bursts at --spike per second on top
  bad-supplier  another Supplier in portal A ("Bad Supplier") binds with wrong passwords, sends broken
                packets, floods without reading answers, then stops reading altogether
  slow-client   the Stream's main Client route answers submit_sm --slow-delay seconds late
  down-client   the Stream's main Client route drops its bind and refuses new ones (failover must carry it)
  db-restart    the database restarts (--db-restart-cmd, or the line "SOAK: restart the database now" for
                scripts/soak.sh to act on)
  recovery      back to normal; latency must come back

Pass/fail
  drops         every message we accepted (submit_sm_resp 0) from Stream or Neighbour gets its receipt
  refusals      Stream and Neighbour get no error answers, except while the database is down
  cross-account Neighbour's 95th-percentile trip in every phase stays within --slack of its baseline, and so
                does Stream's in spike and bad-supplier (things that happened to somebody else)
  latency       Stream's 95th-percentile trip stays under --max-trip (slow-client: plus --slow-delay)
  binds         Stream and Neighbour stay bound outside the database restart
  recovery      Stream's trip in recovery is back within --slack of baseline

Known bugs: a check listed in KNOWN_ISSUES is reported as KNOWN with its issue number and doesn't fail the
run. When the fix lands the check passes, the run says so, and the fixing PR removes the line.

    python manage.py soak_test --smpp-host 127.0.0.1 --vendor-host 127.0.0.1 --listen 127.0.0.1 --phase 20
    docker compose exec -T web python manage.py soak_test --phase 120         # test copy, see docs/stability.md
"""
import asyncio
import shlex
import struct
import subprocess
import time
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from .load_test import (BIND_TRX, DELIVER_SM, ENQUIRE_LINK, RESP, RTHROTTLED, SUBMIT_SM, PretendCustomer,
                        PretendRoute, fmt, pct, pdu, read_pdu)

PORTAL_A, PORTAL_B = "Soak test A", "Soak test B"
PHASES = ["baseline", "spike", "bad-supplier", "slow-client", "down-client", "db-restart", "recovery"]
DB_MARKER = "SOAK: restart the database now"

# check name -> GitHub issue number. Keep this short: every entry is a known way the stream can break.
KNOWN_ISSUES = {
}


def outside_restart(refusals, windows):
    """Classify submit_sm_resp by arrival, even for submits already in flight at restart."""
    db = windows.get("db-restart")
    if not db:
        return list(refusals)
    # Phase transitions can run late. Use the actual recovery start when recorded.
    end = windows["recovery"][0] if "recovery" in windows else db[1]
    return [(sent, status, answered) for sent, status, answered in refusals if not db[0] <= answered < end]


def refusal_detail(name, sent, status, answered, db):
    detail = f"{name} submit_sm_resp {status:#04x} after {answered - sent:.3f}s"
    if db:
        detail += f" (sent {sent - db[0]:+.3f}s, answered {answered - db[0]:+.3f}s relative to restart)"
    return detail


class Route(PretendRoute):
    """A pretend Client SMSC that can be made slow or taken down and brought back. Like a real SMSC, a receipt
    it couldn't send because the bind was down is kept and sent once we bind again."""

    def __init__(self, name, **kw):
        super().__init__(name, **kw)
        self.writers = set()
        self.down = False
        self.backlog = []     # receipts (deliver_sm bodies) waiting for a bind
        self.live = []        # send functions of the binds that are up

    async def start(self, host, port=0):
        self.host = host
        port = await super().start(host, port)
        return port

    async def session(self, reader, writer):
        if self.down:
            writer.close()
            return
        self.writers.add(writer)
        seq_out = [0]
        lock = asyncio.Lock()

        async def send(data):
            async with lock:
                writer.write(data)
                await writer.drain()

        async def receipt(rbody):
            for target in [send] + [f for f in self.live if f is not send]:
                try:
                    seq_out[0] += 1
                    await target(pdu(DELIVER_SM, 0, seq_out[0], rbody))
                    return
                except (ConnectionError, OSError):
                    continue
            self.backlog.append(rbody)

        async def answer_submit(seq, body):
            if self.submit_delay:
                await asyncio.sleep(self.submit_delay)
            self.next_id += 1
            vid = f"{self.next_id:x}"
            try:
                await send(pdu(SUBMIT_SM | RESP, 0, seq, vid.encode() + b"\0"))
            except (ConnectionError, OSError):
                return        # we never answered, so as far as the router knows we never took it
            self.taken += 1
            await asyncio.sleep(self.dlr_delay)
            pos = body.index(b"\0") + 3
            end = body.index(b"\0", pos)
            src = body[pos:end].decode("latin-1")
            pos = end + 3
            end = body.index(b"\0", pos)
            dst = body[pos:end].decode("latin-1")
            stamp = time.strftime("%y%m%d%H%M", time.gmtime())
            text = (f"id:{vid} sub:001 dlvrd:001 submit date:{stamp} done date:{stamp} stat:DELIVRD err:000 "
                    "text:").encode()
            await receipt(b"\0" + bytes([1, 1]) + dst.encode() + b"\0" + bytes([5, 0]) + src.encode() + b"\0"
                          + bytes([0x04, 0, 0]) + b"\0\0" + bytes([0, 0, 0, 0, len(text)]) + text)

        try:
            while True:
                cmd, status, seq, body = await read_pdu(reader)
                if cmd in (0x01, 0x02, BIND_TRX):
                    await send(pdu(cmd | RESP, 0, seq, b"pretend\0"))
                    self.live.append(send)
                    backlog, self.backlog = self.backlog, []
                    for rbody in backlog:
                        asyncio.get_running_loop().create_task(receipt(rbody))
                elif cmd == SUBMIT_SM:
                    asyncio.get_running_loop().create_task(answer_submit(seq, body))
                elif cmd == ENQUIRE_LINK:
                    await send(pdu(ENQUIRE_LINK | RESP, 0, seq))
                elif cmd == 0x06:
                    await send(pdu(0x06 | RESP, 0, seq))
                    break
                elif cmd & RESP:
                    pass
                else:
                    await send(pdu(0x80000000, 0x03, seq))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if send in self.live:
                self.live.remove(send)
            self.writers.discard(writer)
            writer.close()

    async def take_down(self):
        self.down = True
        self.server.close()
        for w in list(self.writers):
            w.close()

    async def bring_up(self):
        self.down = False
        for _ in range(20):
            try:
                self.server = await asyncio.start_server(self.session, self.host, self.port)
                return
            except OSError:
                await asyncio.sleep(0.5)
        raise CommandError(f"{self.name}: couldn't listen on port {self.port} again")


class Partner(PretendCustomer):
    """A pretend Supplier sending to us, that reconnects like a real one and keeps per-phase figures."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.trip_ids = []  # synthetic SMPP message IDs aligned with trips
        self.trips = []            # (sent at, trip seconds)
        self.refused = []          # (sent at, status, answered at)
        self.submit_times = []     # (sent at, seconds to submit_sm_resp)
        self.drops = []            # times the connection closed under it
        self.host = self.port = None
        self.connected = asyncio.Event()

    async def connect(self, host, port):
        self.host, self.port = host, port
        await super().connect(host, port)
        self.connected.set()

    async def read_loop(self):
        try:
            while True:
                cmd, status, seq, body = await read_pdu(self.reader)
                if cmd == SUBMIT_SM | RESP:
                    at = self.waiting.pop(seq, None)
                    self.free.release()
                    if at is None:
                        continue
                    answered = time.monotonic()
                    self.resp_times.append(answered - at)
                    self.submit_times.append((at, answered - at))
                    if status == 0:
                        self.ok += 1
                        self.ids[body.split(b"\0")[0].decode()] = at
                    elif status == RTHROTTLED:
                        self.throttled += 1
                        self.refused.append((at, status, answered))
                    else:
                        self.errors += 1
                        self.refused.append((at, status, answered))
                elif cmd == DELIVER_SM:
                    asyncio.get_running_loop().create_task(self.on_receipt(seq, body))
                elif cmd == ENQUIRE_LINK:
                    await self.send(pdu(ENQUIRE_LINK | RESP, 0, seq))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        if self.closing:
            return
        # The connection went under us: what a real Supplier sees. Messages waiting for an answer are lost
        # to the sender (it never learnt our ID), so free their window slots and bind again.
        if self.planned:
            self.planned = False
        else:
            self.drops.append(time.monotonic())
        self.connected.clear()
        for _ in list(self.waiting):
            self.free.release()
        self.lost_unanswered += len(self.waiting)
        self.waiting.clear()
        asyncio.get_running_loop().create_task(self.rebind())

    async def rebind(self):
        while not self.closing:
            try:
                await super().connect(self.host, self.port)
                self.connected.set()
                self.rebound_at = time.monotonic()
                return
            except (OSError, CommandError, asyncio.IncompleteReadError, ConnectionError) as e:
                self.rebind_errors.append(str(e))
                await asyncio.sleep(2)

    async def on_receipt(self, seq, body):
        from .load_test import ID_RE
        m = ID_RE.search(body)
        if m:
            at = self.ids.pop(m.group(1).decode(), None)
            if at is not None:
                self.receipts += 1
                self.trip_ids.append(m.group(1).decode())
                self.trips.append((at, time.monotonic() - at))
                self.trip_times.append(time.monotonic() - at)
        try:
            await self.send(pdu(DELIVER_SM | RESP, 0, seq, b"\0"))
        except (ConnectionError, OSError):
            pass

    async def submit(self, destination):
        await self.connected.wait()
        await super().submit(destination)

    async def close(self):
        self.closing = True
        await super().close()

    closing = False
    planned = False
    lost_unanswered = 0
    rebound_at = None

    async def reconnect(self):
        """A normal, deliberate reconnect (what every carrier does now and then)."""
        self.planned = True
        self.rebound_at = None
        self.writer.close()

    @property
    def rebind_errors(self):
        if not hasattr(self, "_rebind_errors"):
            self._rebind_errors = []
        return self._rebind_errors


class BadSupplier:
    """Everything a broken or hostile Supplier does to an SMPP server, one after another, in a loop."""

    def __init__(self, login, password, host, port):
        self.login, self.password, self.host, self.port = login, password, host, port
        self.done = {}

    def note(self, what):
        self.done[what] = self.done.get(what, 0) + 1

    async def raw(self, data, read=True):
        r, w = await asyncio.open_connection(self.host, self.port)
        try:
            w.write(data)
            await w.drain()
            if read:
                try:
                    await asyncio.wait_for(r.read(1024), 2)
                except asyncio.TimeoutError:
                    pass
        finally:
            w.close()

    def bind_pdu(self, password, seq=1):
        body = self.login.encode() + b"\0" + password.encode() + b"\0\0" + bytes([0x34, 0, 0]) + b"\0"
        return pdu(BIND_TRX, 0, seq, body)

    async def bound(self):
        r, w = await asyncio.open_connection(self.host, self.port)
        w.write(self.bind_pdu(self.password))
        await w.drain()
        await read_pdu(r)
        return r, w

    async def run(self, until):
        rounds = 0
        while time.monotonic() < until:
            rounds += 1
            try:
                # 1. Wrong password, a few times (a customer with the old password in their config).
                for _ in range(6):
                    await self.raw(self.bind_pdu("wrongpw"))
                    self.note("wrong-password binds")
                # 2. Broken packets: too short, absurdly long, unknown command, truncated submit_sm.
                await self.raw(struct.pack(">IIII", 8, SUBMIT_SM, 0, 1))
                await self.raw(struct.pack(">IIII", 0x7FFFFFFF, SUBMIT_SM, 0, 1))
                r, w = await self.bound()
                w.write(pdu(0x00000777, 0, 2) + pdu(SUBMIT_SM, 0, 3, b"\0\x05\0Trunc"))
                await w.drain()
                await asyncio.sleep(0.2)
                w.close()
                self.note("broken packets")
                # 3. Flood: 500 submit_sm without reading a single answer, then hang up.
                r, w = await self.bound()
                text = b"flood"
                body = (b"\0" + bytes([5, 0]) + b"Flood\0" + bytes([1, 1]) + b"447700900000\0"
                        + bytes([0, 0, 0]) + b"\0\0" + bytes([1, 0, 0, 0, len(text)]) + text)
                w.write(b"".join(pdu(SUBMIT_SM, 0, 100 + i, body) for i in range(500)))
                await w.drain()
                await asyncio.sleep(1)
                w.close()
                self.note("floods of 500 unread")
                # 4. Bind, then never read again (their side hung): receipts back up on our side.
                r, w = await self.bound()
                self.note("hung binds")
                await asyncio.sleep(min(10, max(0, until - time.monotonic())))
                w.close()
            except (OSError, asyncio.IncompleteReadError, ConnectionError) as e:
                self.note(f"connection errors ({type(e).__name__})")
                await asyncio.sleep(1)
        return rounds


class Command(BaseCommand):
    help = "Stability (soak) test: constant wholesale stream + spikes + misbehaving partners (test/local only)."

    def add_arguments(self, p):
        p.add_argument("--voice", action="store_true", help="Include the disposable Compose voice phase")
        p.add_argument("--smpp-host", default="smpp")
        p.add_argument("--smpp-port", type=int, default=settings.SMPP_SERVER_PORT)
        p.add_argument("--vendor-host", default="web",
                       help="Name the router uses to reach the pretend Client routes (this container; "
                            "127.0.0.1 locally).")
        p.add_argument("--listen", default="0.0.0.0")
        p.add_argument("--phase", type=int, default=30, help="Seconds per phase.")
        p.add_argument("--phases", default=",".join(PHASES),
                       help="Comma-separated subset to run (baseline always runs first).")
        p.add_argument("--stream", type=float, default=20, help="Stream's messages per second, all the time.")
        p.add_argument("--neighbour", type=float, default=5, help="Neighbour's messages per second.")
        p.add_argument("--spike", type=float, default=100, help="Spiker's messages per second in the spike.")
        p.add_argument("--slow-delay", type=float, default=3.0)
        p.add_argument("--max-trip", type=float, default=10.0)
        p.add_argument("--slack", type=float, default=2.0,
                       help="Seconds a p95 trip may rise over its baseline before it counts as impact.")
        p.add_argument("--drain", type=int, default=120)
        p.add_argument("--db-restart-cmd", default="",
                       help="Shell command that restarts the database (e.g. 'service postgresql restart'). "
                            "Without it, the command prints the line scripts/soak.sh acts on.")

    def handle(self, *a, **o):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: the soak test only runs on test and local copies.")
        phases = [p.strip() for p in o["phases"].split(",") if p.strip()]
        unknown = set(phases) - set(PHASES)
        if unknown:
            raise CommandError(f"Unknown phase(s): {', '.join(sorted(unknown))}. Choose from {', '.join(PHASES)}.")
        o["phase_list"] = ["baseline"] + [p for p in PHASES if p in phases and p != "baseline"]
        self.voice_checks = []
        asyncio.run(self.run(o))

    # ---------- setup ----------

    def setup(self, o, ports):
        from core.models import Country, Tenant
        from core.tenancy import use_tenant
        from crm.models import Account, SmppUser
        from wholesale.models import BuyRate, Customer, SellRate, SmppTestSettings, Vendor, VendorBind
        gb = Country.objects.get(iso2="GB")
        logins = {}

        def route(tenant, title, port, rate):
            acc, _ = Account.objects.get_or_create(title=title, defaults={"is_client": True})
            Account.objects.filter(pk=acc.pk).update(client_kind="route", active=True)
            Vendor.objects.update_or_create(account=acc, defaults={"enabled": True})
            VendorBind.objects.update_or_create(account=acc, title="Soak SMSC", defaults=dict(
                host=o["vendor_host"], port=port, username=f"sk{title[-1]}{tenant.pk}"[:16], password="skpw",
                bind_mode=VendorBind.TRX, tps=1000, window=200, enabled=True))
            BuyRate.objects.update_or_create(account=acc, country=gb, network=None, defaults={"rate": rate})

        def supplier(title, login, tps=1000):
            acc, _ = Account.objects.get_or_create(title=title, defaults={"is_supplier": True})
            Account.objects.filter(pk=acc.pk).update(active=True)
            Customer.objects.update_or_create(account=acc, defaults={"enabled": True, "route_plan": None})
            SellRate.objects.update_or_create(account=acc, country=gb, network=None,
                                              defaults={"rate": Decimal("0.010")})
            u, _ = SmppUser.objects.update_or_create(username=login, defaults=dict(
                account=acc, title=title, password="skpw", role=SmppUser.WHOLESALE, enabled=True, ip=""))
            SmppTestSettings.objects.update_or_create(smpp_user=u, defaults=dict(test_mode=False, tps=tps))
            logins[title] = (login, "skpw")

        a, _ = Tenant.objects.get_or_create(name=PORTAL_A, defaults={"company_name": "Soak test A (fake)"})
        b, _ = Tenant.objects.get_or_create(name=PORTAL_B, defaults={"company_name": "Soak test B (fake)"})
        with use_tenant(a):
            # Main is cheapest so it takes the stream; Backup is the failover.
            route(a, "Soak main route 1", ports[0], Decimal("0.004"))
            route(a, "Soak backup route 2", ports[1], Decimal("0.005"))
            from wholesale.replay_soak import ReplayProbe
            self.replay = ReplayProbe(gb)
            supplier("Stream", "skstream")
            supplier("Spiker", "skspike")
            supplier("Bad Supplier", "skbad", tps=50)
        with use_tenant(b):
            route(b, "Soak neighbour route 3", ports[2], Decimal("0.004"))
            supplier("Neighbour", "skneigh")
        return (a, b), logins

    def bound_ports(self, tenants):
        from core.tenancy import use_tenant
        from wholesale.models import VendorBind
        ports = set()
        for t in tenants:
            with use_tenant(t):
                ports |= set(VendorBind.objects.filter(title="Soak SMSC", enabled=True, bound=True)
                             .values_list("port", flat=True))
        return ports

    # ---------- run ----------

    async def pace(self, partner, rate_fn, until, prefix):
        """Send at rate_fn() per second until `until`, on this partner's own task (one slow partner can't hold
        up another's sending)."""
        n, due, last = 0, 0.0, time.monotonic()
        while (now := time.monotonic()) < until:
            due += rate_fn() * (now - last)
            last = now
            while due >= 1 and time.monotonic() < until:
                try:
                    await asyncio.wait_for(partner.submit(f"{prefix}{n % 100000:05d}"), 5)
                except (asyncio.TimeoutError, ConnectionError, OSError):
                    partner.stalled = getattr(partner, "stalled", 0) + 1
                n += 1
                due -= 1
            await asyncio.sleep(0.01)

    async def run(self, o):
        from asgiref.sync import sync_to_async
        w = self.stdout.write
        routes = [Route("main route 1"), Route("backup route 2"), Route("neighbour route 3")]
        ports = [await r.start(o["listen"]) for r in routes]
        tenants, logins = await sync_to_async(self.setup)(o, ports)
        w(f"Pretend Client routes on {ports}; waiting for the router to bind to them...")
        deadline = time.monotonic() + 90
        while set(ports) - await sync_to_async(self.bound_ports)(tenants):
            if time.monotonic() > deadline:
                raise CommandError("The router didn't bind to the pretend routes within 90 s. Is the router "
                                   "running, and can it reach --vendor-host?")
            await asyncio.sleep(1)
        w("Router bound to all three routes.")

        stream = Partner("Stream", *logins["Stream"])
        stream.planned_reconnect_done = None
        neighbour = Partner("Neighbour", *logins["Neighbour"])
        spiker = Partner("Spiker", *logins["Spiker"])
        for p in (stream, neighbour, spiker):
            for attempt in range(3):   # a first bind can be dropped after a database restart (#123)
                try:
                    await p.connect(o["smpp_host"], o["smpp_port"])
                    break
                except (OSError, asyncio.IncompleteReadError, ConnectionError):
                    if attempt == 2:
                        raise CommandError(f"{p.name} couldn't bind to the SMPP server at "
                                           f"{o['smpp_host']}:{o['smpp_port']}.")
                    await asyncio.sleep(2)

        await self.replay.start()
        delayed = asyncio.create_task(self.replay.delayed())
        P = o["phase"]
        windows = {}   # phase -> (start, end) monotonic
        spiking = [False]
        start = time.monotonic()
        total = P * len(o["phase_list"])
        end = start + total
        senders = [
            asyncio.create_task(self.pace(stream, lambda: o["stream"], end, "4477001")),
            asyncio.create_task(self.pace(neighbour, lambda: o["neighbour"], end, "4477002")),
            asyncio.create_task(self.pace(spiker, lambda: o["spike"] if spiking[0] else 0, end, "4477003")),
        ]
        bad = BadSupplier(*logins["Bad Supplier"], o["smpp_host"], o["smpp_port"])
        main_route = routes[0]
        self.db_restart = None
        for name in o["phase_list"]:
            t0 = time.monotonic()
            windows[name] = (t0, t0 + P)
            w(f"[{t0 - start:5.0f} s] phase {name}")
            if bad.done and not stream.planned_reconnect_done:
                # The first phase after the Bad Supplier: Stream reconnects, as carriers do now and then.
                stream.planned_reconnect_done = t0
                await stream.reconnect()
            if name == "spike":
                spiking[0] = True
            elif name == "bad-supplier":
                asyncio.create_task(bad.run(t0 + P))
            elif name == "slow-client":
                main_route.submit_delay = o["slow_delay"]
            elif name == "down-client":
                await main_route.take_down()
            elif name == "db-restart":
                await self.restart_db(o)
            while time.monotonic() < t0 + P:
                await asyncio.sleep(1)
            spiking[0] = False
            main_route.submit_delay = 0.0
            if main_route.down:
                await main_route.bring_up()
            w(f"           stream: sent {stream.sent}, receipts {stream.receipts}; "
              f"neighbour: sent {neighbour.sent}, receipts {neighbour.receipts}")
        await asyncio.gather(*senders, delayed)
        self.replay_check = await asyncio.to_thread(self.replay.finish)
        w(f"api-replay: {self.replay_check[2] or 'passed'}")

        w(f"Sending done. Waiting up to {o['drain']} s for receipts...")
        drain_end = time.monotonic() + o["drain"]
        while time.monotonic() < drain_end:
            if all(p.receipts >= p.ok and not p.waiting for p in (stream, neighbour)):
                break
            await asyncio.sleep(1)
        for p in (stream, neighbour, spiker):
            await p.close()
        for r in routes:
            r.server.close()
        if o["voice"]:
            from wholesale import voice_soak
            self.voice_checks = await sync_to_async(voice_soak.run)(P, self.stdout)
        self.report(o, windows, stream, neighbour, spiker, bad, routes)

    async def restart_db(self, o):
        if o["db_restart_cmd"]:
            self.stdout.write(f"           running: {o['db_restart_cmd']}")
            proc = await asyncio.create_subprocess_exec(*shlex.split(o["db_restart_cmd"]),
                                                        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            await proc.wait()
            self.db_restart = proc.returncode
        else:
            self.stdout.write(DB_MARKER)
            self.stdout.flush()
            self.db_restart = "script"

    # ---------- report ----------

    def report(self, o, windows, stream, neighbour, spiker, bad, routes):
        w = self.stdout.write
        db = windows.get("db-restart")
        # Bind drops alone get 15 seconds for services to reconnect.
        in_db = (lambda t: db[0] <= t < db[1] + 15) if db else (lambda t: False)

        rc = stream.planned_reconnect_done
        near_rc = (lambda t: rc - 3 <= t < rc + 3) if rc else (lambda t: False)

        def p95(partner, name, *, submit=False):
            # Messages sent around Stream's planned reconnect have their own check (reconnect-receipts).
            s, e = windows[name]
            if name == "slow-client" and "down-client" in windows:
                # The last ones are taken by the route just before it goes down; like a real SMSC it keeps
                # their receipts until we bind again, which is the Client's outage, not ours.
                e -= o["slow_delay"] + 3
            samples = partner.submit_times if submit else partner.trips
            return pct([duration for at, duration in samples if s <= at < e and not near_rc(at)], 95)

        w("")
        w(f"{'phase':14} {'Stream p95':>11} {'Neighbour p95':>14}")
        for name in windows:
            w(f"{name:14} {fmt(p95(stream, name)):>11} {fmt(p95(neighbour, name)):>14}")
        w("")
        w("Time to submit_sm_resp (same send windows as receipt trips):")
        for name in windows:
            w(f"{name:14} Stream {fmt(p95(stream, name, submit=True))}, "
              f"Neighbour {fmt(p95(neighbour, name, submit=True))}")
        for p in (stream, neighbour, spiker):
            w(f"{p.name:10} sent {p.sent}, taken {p.ok}, refused {p.errors}, throttled {p.throttled}, "
              f"receipts {p.receipts}, binds lost {len(p.drops)}, unanswered when lost {p.lost_unanswered}")
        w(f"Bad Supplier did: " + (", ".join(f"{k} x{v}" for k, v in bad.done.items()) or "nothing"))
        w("Routes took: " + ", ".join(f"{r.name} {r.taken}" for r in routes))

        checks = [self.replay_check, *self.voice_checks]   # (name, ok, detail)

        def check(name, ok, detail):
            checks.append((name, ok, detail))

        def phase_of(t):
            if db and db[0] - 5 <= t < db[0]:
                return "db-restart"   # its receipt was due while the database was down
            for name, (s, e) in windows.items():
                if s <= t < e:
                    return name
            return "after"

        for p in (stream, neighbour):
            missing = {}
            for at in p.ids.values():          # accepted, receipt never came
                missing[phase_of(at)] = missing.get(phase_of(at), 0) + 1
            for name in windows:
                n = missing.get(name, 0)
                check(f"drops:{p.name}:{name}", n == 0,
                      f"{p.name}: {n} messages accepted during {name} never got a receipt")
            bad_refusals = outside_restart(p.refused, windows)
            for at, status, end in bad_refusals[:10]:
                w(refusal_detail(p.name, at, status, end, db))
            check(f"refusals:{p.name}", not bad_refusals,
                  f"{p.name}: {len(bad_refusals)} refused outside the database restart "
                  f"(codes {sorted({hex(s) for _, s, _ in bad_refusals})})")
            bad_drops = [t for t in p.drops if not in_db(t)]
            check(f"binds:{p.name}", not bad_drops, f"{p.name}: bind lost {len(bad_drops)} time(s) outside the "
                                                    "database restart")
        if stream.planned_reconnect_done:
            took = (stream.rebound_at - stream.planned_reconnect_done) if stream.rebound_at else None
            check("reconnect:Stream", took is not None and took < 10,
                  f"Stream couldn't bind again after a normal reconnect following the Bad Supplier's wrong "
                  f"passwords from the same address (" + (f"took {took:.0f} s" if took else "never did; last "
                  f"error: {(stream.rebind_errors or ['none'])[-1]}") + ")")
        if rc:
            around = [trip for at, trip in stream.trips if near_rc(at)]
            worst = max(around) if around else None
            if worst is not None and worst > o["max_trip"]:
                for mid, (at, trip) in zip(stream.trip_ids, stream.trips):
                    if near_rc(at) and trip > o["max_trip"]:
                        w(f"Slow reconnect receipt id={mid} sent={at-rc:+.3f}s "
                          f"received={at+trip-rc:+.3f}s trip={trip:.3f}s relative to reconnect")
            check("reconnect-receipts:Stream", worst is None or worst <= o["max_trip"],
                  f"receipts for messages sent just before Stream reconnected took up to {fmt(worst)} "
                  f"(limit {o['max_trip']:g} s)")
        if db:
            check("db-restart:ran", self.db_restart in (0, "script"),
                  f"database restart command failed (exit {self.db_restart})")
        base_s, base_n = p95(stream, "baseline"), p95(neighbour, "baseline")
        for partner, baseline in ((stream, base_s), (neighbour, base_n)):
            check(f"baseline:{partner.name}", baseline is not None,
                  f"{partner.name}: missing receipt baseline for cross-account checks")
        slack = o["slack"]
        for name in windows:
            if name == "baseline":
                continue
            n95 = p95(neighbour, name)
            if name != "db-restart" and base_n is not None:
                check(f"cross-account:Neighbour:{name}", n95 is not None and n95 <= base_n + slack,
                      f"Neighbour (another portal) p95 {fmt(n95)} in {name}, baseline {fmt(base_n)}")
            s95 = p95(stream, name)
            if name in ("spike", "bad-supplier") and base_s is not None:
                check(f"cross-account:Stream:{name}", s95 is not None and s95 <= base_s + slack,
                      f"Stream p95 {fmt(s95)} while another Supplier in its portal did {name}, "
                      f"baseline {fmt(base_s)}")
            if name not in ("db-restart",):
                limit = o["max_trip"] + (o["slow_delay"] if name == "slow-client" else 0)
                check(f"latency:Stream:{name}", s95 is None or s95 <= limit,
                      f"Stream p95 {fmt(s95)} in {name} (limit {limit:g} s)")
            if name == "recovery" and base_s is not None:
                check("recovery:Stream", s95 is not None and s95 <= base_s + slack,
                      f"Stream p95 {fmt(s95)} after recovery, baseline {fmt(base_s)}")
        if "down-client" in windows:
            check("failover:Stream", routes[1].taken > 0, "backup route took nothing while the main route was down")

        w("")
        failed, known, fixed = [], [], []
        for name, ok, detail in checks:
            issue = KNOWN_ISSUES.get(name)
            if ok and issue:
                fixed.append(f"PASSED {name} (#{issue}) this run. If #{issue} is fixed, remove it from KNOWN_ISSUES; "
                             "some known problems only show when timing lines up")
            elif ok:
                continue
            elif issue:
                known.append(f"KNOWN {detail} (#{issue})")
            else:
                failed.append(f"FAIL  {detail}  [{name}]")
        for line in known + fixed + failed:
            w(line)
        w(f"{len(checks)} checks: {len(checks) - len(failed) - len(known)} passed, {len(known)} known, "
          f"{len(failed)} failed.")
        if failed:
            raise CommandError(f"{len(failed)} stability problem(s).")
        w("PASS  the stream survived every phase.")
