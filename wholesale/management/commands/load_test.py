"""Load test for outbound SMS, end to end over real SMPP (test and local copies only).

    docker compose exec -T web python manage.py load_test --rate 45 --seconds 600
    python manage.py load_test --smpp-host 127.0.0.1 --vendor-host 127.0.0.1 --rate 45 --seconds 60   # local

It sets up (once) a "Load test" portal with pretend customers and pretend Clients (routes), then:

 1. starts the pretend Clients' SMSCs inside this command: they take every submit_sm, answer with their own
    message ID, and send a DELIVRD receipt a moment later, like a real route;
 2. waits for the router to bind out to them;
 3. binds each pretend customer to this copy's SMPP server and sends at the asked rate, spread over the
    customers, for the asked time (optionally with bursts on top);
 4. answers every receipt the customers get back and measures, per customer:
      - how long our submit_sm_resp took (what a customer feels while sending),
      - how long until their receipt arrived (the whole trip: us -> router -> Client -> receipt -> us -> them).

Scenarios for "one bad partner must not slow the others":
  --slow-customer   one customer answers its receipts 10 s late (or never, with --slow-never),
  --slow-route      one of the two routes answers submit_sm 3 s late and has a small window.

Prints a report and exits non-zero if the healthy customers lost messages or the trip got too slow.
Refuses on the live copy. Nothing here leaves the server: the routes are pretend SMSCs in this process.
"""
import asyncio
import random
import re
import statistics
import struct
import time
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

PORTAL = "Load test"
BIND_TRX, SUBMIT_SM, DELIVER_SM, UNBIND, ENQUIRE_LINK, RESP = 0x09, 0x04, 0x05, 0x06, 0x15, 0x80000000
GENERIC_NACK = 0x80000000
RTHROTTLED = 0x58
ID_RE = re.compile(rb"id:(\S+)")


def pdu(cmd, status, seq, body=b""):
    return struct.pack(">IIII", 16 + len(body), cmd, status, seq) + body


async def read_pdu(reader):
    head = await reader.readexactly(16)
    length, cmd, status, seq = struct.unpack(">IIII", head)
    body = await reader.readexactly(length - 16) if length > 16 else b""
    return cmd, status, seq, body


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def fmt(seconds):
    return "-" if seconds is None else (f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f} s")


# ---------- pretend Client SMSC (a route we send to) ----------

class PretendRoute:
    """An SMSC that takes everything. submit_delay: seconds before its submit_sm_resp. dlr_delay: before the
    receipt. Receipts go back on the same bind (we bind transceiver)."""

    def __init__(self, name, submit_delay=0.0, dlr_delay=1.0):
        self.name, self.submit_delay, self.dlr_delay = name, submit_delay, dlr_delay
        self.taken = 0
        self.next_id = random.randint(10_000_000, 90_000_000)
        self.server = None

    async def start(self, host, port=0):
        self.server = await asyncio.start_server(self.session, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def session(self, reader, writer):
        seq_out = [0]
        lock = asyncio.Lock()

        async def send(data):
            async with lock:
                writer.write(data)
                await writer.drain()

        async def answer_submit(seq, body):
            if self.submit_delay:
                await asyncio.sleep(self.submit_delay)
            self.next_id += 1
            vid = f"{self.next_id:x}"
            self.taken += 1
            await send(pdu(SUBMIT_SM | RESP, 0, seq, vid.encode() + b"\0"))
            await asyncio.sleep(self.dlr_delay)
            pos = body.index(b"\0") + 3            # service_type, src ton/npi
            end = body.index(b"\0", pos)
            src = body[pos:end].decode("latin-1")
            pos = end + 3
            end = body.index(b"\0", pos)
            dst = body[pos:end].decode("latin-1")
            stamp = time.strftime("%y%m%d%H%M", time.gmtime())
            text = f"id:{vid} sub:001 dlvrd:001 submit date:{stamp} done date:{stamp} stat:DELIVRD err:000 text:"
            text = text.encode()
            rbody = (b"\0" + bytes([1, 1]) + dst.encode() + b"\0" + bytes([5, 0]) + src.encode() + b"\0"
                     + bytes([0x04, 0, 0]) + b"\0\0" + bytes([0, 0, 0, 0, len(text)]) + text)
            seq_out[0] += 1
            await send(pdu(DELIVER_SM, 0, seq_out[0], rbody))

        try:
            while True:
                cmd, status, seq, body = await read_pdu(reader)
                if cmd in (0x01, 0x02, BIND_TRX):
                    await send(pdu(cmd | RESP, 0, seq, b"pretend\0"))
                elif cmd == SUBMIT_SM:
                    asyncio.get_running_loop().create_task(answer_submit(seq, body))
                elif cmd == ENQUIRE_LINK:
                    await send(pdu(ENQUIRE_LINK | RESP, 0, seq))
                elif cmd == UNBIND:
                    await send(pdu(UNBIND | RESP, 0, seq))
                    break
                elif cmd & RESP:
                    pass
                else:
                    await send(pdu(GENERIC_NACK, 0x03, seq))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


# ---------- pretend customer (binds to our SMPP server and sends) ----------

class PretendCustomer:
    def __init__(self, name, login, password, window=50, receipt_delay=0.0, never_answer=False):
        self.name, self.login, self.password, self.window = name, login, password, window
        self.receipt_delay, self.never_answer = receipt_delay, never_answer
        self.sent = self.ok = self.throttled = self.errors = 0
        self.resp_times, self.trip_times = [], []
        self.waiting = {}      # seq -> sent at
        self.ids = {}          # our message id -> sent at
        self.receipts = 0
        self.seq = 0
        self.free = None

    async def connect(self, host, port):
        self.reader, self.writer = await asyncio.open_connection(host, port)
        self.lock = asyncio.Lock()
        self.free = asyncio.Semaphore(self.window)
        body = self.login.encode() + b"\0" + self.password.encode() + b"\0\0" + bytes([0x34, 0, 0]) + b"\0"
        self.seq += 1
        self.writer.write(pdu(BIND_TRX, 0, self.seq, body))
        await self.writer.drain()
        cmd, status, _, _ = await read_pdu(self.reader)
        if status:
            raise CommandError(f"{self.name}: bind refused 0x{status:02X}")
        self.reader_task = asyncio.get_running_loop().create_task(self.read_loop())

    async def send(self, data):
        async with self.lock:
            self.writer.write(data)
            await self.writer.drain()

    async def submit(self, destination):
        await self.free.acquire()
        self.seq = self.seq % 0x7FFFFFFF + 1
        text = f"Load test {self.sent} from {self.name}".encode()
        body = (b"\0" + bytes([5, 0]) + b"LoadTest\0" + bytes([1, 1]) + destination.encode() + b"\0"
                + bytes([0, 0, 0]) + b"\0\0" + bytes([1, 0, 0, 0, len(text)]) + text)
        self.waiting[self.seq] = time.monotonic()
        self.sent += 1
        await self.send(pdu(SUBMIT_SM, 0, self.seq, body))

    async def read_loop(self):
        try:
            while True:
                cmd, status, seq, body = await read_pdu(self.reader)
                if cmd == SUBMIT_SM | RESP:
                    at = self.waiting.pop(seq, None)
                    self.free.release()
                    if at is None:
                        continue
                    now = time.monotonic()
                    self.resp_times.append(now - at)
                    if status == 0:
                        self.ok += 1
                        self.ids[body.split(b"\0")[0].decode()] = at
                    elif status == RTHROTTLED:
                        self.throttled += 1
                    else:
                        self.errors += 1
                elif cmd == DELIVER_SM:
                    asyncio.get_running_loop().create_task(self.on_receipt(seq, body))
                elif cmd == ENQUIRE_LINK:
                    await self.send(pdu(ENQUIRE_LINK | RESP, 0, seq))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def on_receipt(self, seq, body):
        m = ID_RE.search(body)
        if m:
            at = self.ids.pop(m.group(1).decode(), None)
            if at is not None:
                self.receipts += 1
                self.trip_times.append(time.monotonic() - at)
        if self.never_answer:
            return
        if self.receipt_delay:
            await asyncio.sleep(self.receipt_delay)
        await self.send(pdu(DELIVER_SM | RESP, 0, seq, b"\0"))

    async def close(self):
        try:
            await self.send(pdu(UNBIND, 0, 1))
        except Exception:
            pass
        self.reader_task.cancel()
        self.writer.close()


class Command(BaseCommand):
    help = "End-to-end outbound SMS load test over real SMPP (test and local copies only)."

    def add_arguments(self, p):
        p.add_argument("--smpp-host", default="smpp", help="Where this copy's SMPP server listens (smpp in Docker).")
        p.add_argument("--smpp-port", type=int, default=settings.SMPP_SERVER_PORT)
        p.add_argument("--vendor-host", default="web",
                       help="Name the router uses to reach the pretend routes run by this command "
                            "(the container this runs in, e.g. web; 127.0.0.1 locally).")
        p.add_argument("--listen", default="0.0.0.0", help="Address the pretend routes listen on.")
        p.add_argument("--rate", type=float, default=45, help="Messages per second, all customers together.")
        p.add_argument("--seconds", type=int, default=60)
        p.add_argument("--customers", type=int, default=3)
        p.add_argument("--burst", type=float, default=0,
                       help="Extra messages per second during bursts (10 s every 60 s), on top of --rate.")
        p.add_argument("--drain", type=int, default=120, help="Seconds to wait for the last receipts.")
        p.add_argument("--slow-customer", action="store_true",
                       help="The last customer answers its receipts 10 s late.")
        p.add_argument("--slow-never", action="store_true", help="With --slow-customer: never answers at all.")
        p.add_argument("--slow-route", action="store_true",
                       help="The last customer is routed only to the second route, which answers submit_sm 3 s "
                            "late (window 5). The other customers use route 1 and must not slow down.")
        p.add_argument("--max-trip", type=float, default=10.0,
                       help="Fail if a healthy customer's 95th-percentile trip is over this many seconds.")

    def handle(self, *a, **o):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: the load test only runs on test and local copies.")
        asyncio.run(self.run(o))

    # ---------- the pretend companies ----------

    def setup(self, o, ports):
        from core.models import Country, Tenant
        from core.tenancy import use_tenant
        from crm.models import Account, SmppUser
        from wholesale.models import (BuyRate, Customer, RouteEntry, RoutePlan, SellRate, SmppTestSettings, Vendor,
                                      VendorBind)
        tenant, _ = Tenant.objects.get_or_create(name=PORTAL, defaults={"company_name": "Load test (fake)"})
        gb = Country.objects.get(iso2="GB")
        logins = []
        with use_tenant(tenant):
            for i, port in enumerate(ports):
                acc, _ = Account.objects.get_or_create(title=f"Load route {i + 1}", defaults={"is_client": True})
                Account.objects.filter(pk=acc.pk).update(client_kind="route", active=True)
                Vendor.objects.update_or_create(account=acc, defaults={"enabled": True})
                slow = o["slow_route"] and i == 1
                VendorBind.objects.update_or_create(account=acc, title="Pretend SMSC", defaults=dict(
                    host=o["vendor_host"], port=port, username=f"ldroute{i + 1}", password="ldpw",
                    bind_mode=VendorBind.TRX, tps=1000, window=5 if slow else 200, enabled=True))
                # Route 1 is cheapest, so it takes the traffic; route 2 is the failover.
                BuyRate.objects.update_or_create(account=acc, country=gb, network=None,
                                                 defaults={"rate": Decimal("0.004") + Decimal("0.001") * i})
            slow_plan = None
            if o["slow_route"]:
                slow_plan, _ = RoutePlan.objects.get_or_create(title="Load test: slow route only",
                                                               defaults={"mode": RoutePlan.PRIORITY})
                RoutePlan.objects.filter(pk=slow_plan.pk).update(mode=RoutePlan.PRIORITY)
                slow_route = Account.objects.get(title="Load route 2")
                RouteEntry.objects.filter(plan=slow_plan).exclude(vendor=slow_route).delete()
                RouteEntry.objects.get_or_create(plan=slow_plan, vendor=slow_route, country=None, network=None,
                                                 defaults={"priority": 1})
            for i in range(o["customers"]):
                acc, _ = Account.objects.get_or_create(title=f"Load customer {i + 1}", defaults={"is_supplier": True})
                Account.objects.filter(pk=acc.pk).update(active=True)
                plan = slow_plan if slow_plan and i == o["customers"] - 1 and o["customers"] > 1 else None
                Customer.objects.update_or_create(account=acc, defaults={"enabled": True, "route_plan": plan})
                SellRate.objects.update_or_create(account=acc, country=gb, network=None,
                                                  defaults={"rate": Decimal("0.010")})
                name, pw = f"ldcust{i + 1}", "ldpw"
                u, _ = SmppUser.objects.update_or_create(username=name, defaults=dict(
                    account=acc, title=f"Load customer {i + 1}", password=pw, role=SmppUser.WHOLESALE,
                    enabled=True, ip=""))
                SmppTestSettings.objects.update_or_create(smpp_user=u, defaults=dict(test_mode=False, tps=1000))
                logins.append((f"Customer {i + 1}", name, pw))
            # Earlier runs' routes beyond the ones we run now would never bind: switch them off.
            VendorBind.objects.filter(title="Pretend SMSC").exclude(
                account__title__in=[f"Load route {i + 1}" for i in range(len(ports))]).update(enabled=False)
        return tenant, logins

    def bound_routes(self, tenant):
        from core.tenancy import use_tenant
        from wholesale.models import VendorBind
        with use_tenant(tenant):
            return set(VendorBind.objects.filter(title="Pretend SMSC", enabled=True, bound=True)
                       .values_list("port", flat=True))

    def queued(self, tenant):
        from core.tenancy import use_tenant
        from wholesale.models import OutboundMessage as M
        with use_tenant(tenant):
            return M.objects.filter(status=M.QUEUED).count()

    async def run(self, o):
        from asgiref.sync import sync_to_async
        routes = [PretendRoute("route 1"), PretendRoute("route 2", submit_delay=3.0 if o["slow_route"] else 0)]
        ports = [await r.start(o["listen"]) for r in routes]
        tenant, logins = await sync_to_async(self.setup)(o, ports)
        self.stdout.write(f"Pretend routes listening on {ports}; waiting for the router to bind to them...")
        deadline = time.monotonic() + 90
        while set(ports) - await sync_to_async(self.bound_routes)(tenant):
            if time.monotonic() > deadline:
                raise CommandError("The router didn't bind to the pretend routes within 90 s. Is the router "
                                   "running, and can it reach --vendor-host?")
            await asyncio.sleep(1)
        self.stdout.write("Router bound to both routes.")

        customers = []
        for i, (label, login, pw) in enumerate(logins):
            last = i == len(logins) - 1 and len(logins) > 1
            slow = o["slow_customer"] and last
            on_slow_route = o["slow_route"] and last
            c = PretendCustomer(label + (" (slow to answer receipts)" if slow else "")
                                + (" (on the slow route)" if on_slow_route else ""), login, pw,
                                receipt_delay=10.0 if slow else 0.0, never_answer=slow and o["slow_never"])
            c.slow = slow or on_slow_route
            await c.connect(o["smpp_host"], o["smpp_port"])
            customers.append(c)

        self.stdout.write(f"Sending {o['rate']:g}/s for {o['seconds']} s over {len(customers)} customers"
                          + (f", bursts of +{o['burst']:g}/s for 10 s every minute" if o["burst"] else "") + "...")
        start = time.monotonic()
        n = 0
        due = 0.0
        last_report = start
        while (now := time.monotonic()) - start < o["seconds"]:
            elapsed = now - start
            rate = o["rate"] + (o["burst"] if o["burst"] and elapsed % 60 >= 50 else 0)
            due += rate * (now - getattr(self, "_last_tick", now))
            self._last_tick = now
            tasks = []
            while due >= 1:
                c = customers[n % len(customers)]
                tasks.append(c.submit(f"4477009{n % 100000:05d}"))
                n += 1
                due -= 1
            if tasks:
                await asyncio.gather(*tasks)
            if now - last_report >= 10:
                last_report = now
                q = await sync_to_async(self.queued)(tenant)
                self.stdout.write(f"  {elapsed:5.0f} s: sent {sum(c.sent for c in customers)}, "
                                  f"receipts {sum(c.receipts for c in customers)}, waiting in queue {q}")
            await asyncio.sleep(0.01)
        send_time = time.monotonic() - start

        self.stdout.write(f"Sent {n} in {send_time:.0f} s. Waiting up to {o['drain']} s for receipts...")
        drain_end = time.monotonic() + o["drain"]
        while time.monotonic() < drain_end:
            # Wait for every customer that will answer, including one on the slow route, so its last
            # messages aren't cut off when the routes close (a never-answering customer can't finish).
            finishing = [c for c in customers if not c.never_answer]
            if all(c.receipts >= c.ok and not c.waiting for c in finishing):
                break
            await asyncio.sleep(1)
        for c in customers:
            await c.close()
        for r in routes:
            r.server.close()
        self.report(customers, routes, send_time, o)

    def report(self, customers, routes, send_time, o):
        w = self.stdout.write
        w("")
        w(f"{'Customer':38} {'sent':>7} {'taken':>7} {'thrott':>6} {'error':>6} {'receipts':>8} "
          f"{'resp p50':>9} {'resp p99':>9} {'trip p50':>9} {'trip p95':>9} {'trip max':>9}")
        failed = []
        for c in customers:
            w(f"{c.name:38} {c.sent:7} {c.ok:7} {c.throttled:6} {c.errors:6} {c.receipts:8} "
              f"{fmt(pct(c.resp_times, 50)):>9} {fmt(pct(c.resp_times, 99)):>9} {fmt(pct(c.trip_times, 50)):>9} "
              f"{fmt(pct(c.trip_times, 95)):>9} {fmt(max(c.trip_times) if c.trip_times else None):>9}")
            if c.slow:
                continue
            if c.receipts < c.ok:
                failed.append(f"{c.name}: {c.ok - c.receipts} receipts missing")
            if c.errors:
                failed.append(f"{c.name}: {c.errors} refused")
            p95 = pct(c.trip_times, 95)
            if p95 is not None and p95 > o["max_trip"]:
                failed.append(f"{c.name}: 95% of trips took up to {p95:.1f} s (limit {o['max_trip']:g} s)")
        taken = sum(c.ok for c in customers)
        w("")
        w(f"Taken by us: {taken / send_time:.1f}/s on average. Routes took: "
          + ", ".join(f"{r.name} {r.taken}" for r in routes))
        all_trips = [t for c in customers if not c.slow for t in c.trip_times]
        if all_trips:
            w(f"Whole trip for healthy customers: median {fmt(statistics.median(all_trips))}, "
              f"95% within {fmt(pct(all_trips, 95))}")
        if failed:
            for f in failed:
                w(f"FAIL  {f}")
            raise CommandError(f"{len(failed)} problem(s).")
        w("PASS  every healthy customer got every receipt in time.")
