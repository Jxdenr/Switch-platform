"""Run every way of connecting end to end against pretend carriers, before a real carrier uses it.

Each new carrier so far found a problem nobody had hit, because it was the first live connection of its
kind and the test copy can't connect to real carriers (docs/connection-lessons.md). This closes that gap:
pretend Suppliers and Clients (sms/pretend_carrier.py) run inside this container, and the real services
(web, worker, smpp, router, Jasmin) connect to them, or are connected to, exactly as with a real carrier.

    docker compose exec -T web python manage.py preflight                   # everything
    docker compose exec -T web python manage.py preflight --only numbers    # one part

Parts (names for --only):
  numbers    SMS to our numbers. Every way a Supplier reaches us (they bind to us over SMPP, we bind to
             them through Jasmin, they post over HTTP) to every way we reach a Client (they bind to us,
             we bind to them, we post to their URL), each with a plain SMS, a Unicode SMS, a long SMS
             and a long Unicode SMS. The Client must get each one once, whole and unchanged; the Supplier
             gets a DELIVRD receipt for every part; numbers that aren't ours are sent back (0x0B / 404).
             Broken Clients (server down, URL answering 500, never bound) hold queued SMS all the while:
             nobody else's SMS may wait for them.
  variants   The other ways real Suppliers send: separate transmitter and receiver binds (receipts must
             come back on the receiver), long SMS marked with sar_ TLVs or a 16-bit reference instead of the
             usual header, recipients written +44..., 0044... or with a national number type.
  faults     A down Client's server comes back, and a Client that never bound binds at last: every SMS
             queued for them arrives, once. Clients that answer "slow down" (0x58 on a bind we make or
             theirs to us, 429 on a URL) still get every SMS, once, without long waits. Wrong passwords
             and unknown logins are refused with the right codes. A route that sends its receipt before
             its submit_sm_resp still gets the receipt to the sender.
  wholesale  SMS to numbers that aren't ours, through the router to route Clients: from a sender's bind,
             a full-stream Supplier's bind and the HTTP API. The first route refuses everything (0x45), so
             every message must fail over to the second. Receipts come back to the sender (deliver_sm, or
             the HTTP callback), and a handset's reply reaches the sender.
Calls (SIP both ways) are covered by scripts/voice-test-call.sh and `manage.py route_test_call`, which CI
runs with the real voice switch in the same job.

Refuses on the live copy. Prints one PASS/FAIL line per check and exits non-zero if any failed.
"""
import socket
import time
from decimal import Decimal

import requests
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from sms.pretend_carrier import (BIND_RX, BIND_TRX, PretendBinder, PretendHttp, PretendSmpp, gsm_encode,
                                 long_parts)

PORTAL = "Preflight"
# UK drama-range numbers (Ofcom) the demo data and smoke test never use.
CANDIDATES = [f"447700986{i:03d}" for i in range(1000)]
ELSEWHERE = "447700985"  # numbers nobody holds: wholesale traffic and send-backs
PARTS = ["numbers", "variants", "wholesale", "faults"]
IN_WAYS = ["smpp", "jasmin", "http"]
OUT_WAYS = ["bind", "smsc", "http"]
WAY_NAMES = {"smpp": "Supplier binds to us", "jasmin": "we bind to the Supplier (Jasmin)",
             "http": "Supplier posts over HTTP"}
OUT_NAMES = {"bind": "Client binds to us", "smsc": "we bind to the Client", "http": "we post to the Client"}
KINDS = ["plain", "unicode", "long", "long-unicode"]
BROKEN_QUEUE = 60  # more than one batch of every delivery loop, so a stuck batch would show


def text_for(tag, kind):
    if kind == "plain":
        return f"{tag} plain @ £ _ {{x}} €5"
    if kind == "unicode":
        return f"{tag} ✓ مرحبا 你好 😀"
    if kind == "long":
        return (f"{tag} long " + "the quick brown fox jumps over the lazy dog " * 6).strip()
    return (f"{tag} " + "مرحبا بكم في الاختبار " * 5).strip()


def parts_for(text, kind, ref):
    if kind == "plain":
        return [(0, 0, gsm_encode(text))]
    if kind == "unicode":
        return [(8, 0, text.encode("utf-16-be"))]
    return long_parts(text, unicode=kind == "long-unicode", ref=ref)


class Command(BaseCommand):
    help = "End-to-end check of every connection type against pretend carriers (test and local copies only)."

    def add_arguments(self, p):
        p.add_argument("--only", help="Comma-separated parts: " + ", ".join(PARTS))
        p.add_argument("--web", default="http://localhost:8000", help="This copy's web address, from here.")
        p.add_argument("--smpp-host", default="smpp")
        p.add_argument("--smpp-port", type=int, default=settings.SMPP_SERVER_PORT)
        p.add_argument("--advertise", help="Address the other services reach this container on "
                                           "(default: this container's own IP).")
        p.add_argument("--no-jasmin", action="store_true", help="Leave out binds we make to Suppliers (no Jasmin here).")
        p.add_argument("--wait", type=int, default=90, help="Seconds to wait for things to arrive.")

    def handle(self, *a, **o):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: preflight only runs on test and local copies.")
        only = [t.strip() for t in (o["only"] or ",".join(PARTS)).split(",") if t.strip()]
        bad = [t for t in only if t not in PARTS]
        if bad:
            raise CommandError(f"Unknown part(s) {bad}. Use: {', '.join(PARTS)}")
        self.o, self.results = o, []
        self.in_ways = [w for w in IN_WAYS if not (w == "jasmin" and o["no_jasmin"])]
        self.me = o["advertise"] or socket.gethostbyname(socket.gethostname())
        self.stamp = time.strftime("%H%M%S")
        self.http = PretendHttp(slow_first=4).start()
        self.client_srv = PretendSmpp(tag="C").start()        # a Client's server we bind to
        self.supplier_srv = PretendSmpp(tag="S").start()      # a Supplier's server we bind to (Jasmin)
        self.route_srv = PretendSmpp(tag="R").start()         # a route Client's server (router)
        self.refusing_srv = PretendSmpp(tag="X", submit_status=0x45).start()  # a route that refuses everything
        self.slow_srv = PretendSmpp(tag="T", throttle_first=5).start()        # a Client that says "slow down"
        self.comeback_srv = None
        dead = socket.socket()
        dead.bind(("0.0.0.0", 0))
        self.dead_port = dead.getsockname()[1]
        dead.close()  # nothing listens there: a Client whose server is down
        self.binders = []
        try:
            self.setup()
            for part in only:
                try:
                    getattr(self, "check_" + part)()
                except Exception as e:  # one part failing must not hide the others' results
                    import traceback
                    traceback.print_exc()
                    self.verify(False, f"{part}: crashed", f"{type(e).__name__}: {e}")
        finally:
            for b in self.binders:
                b.close()
            for line in self.results:
                self.stdout.write(line)
            for s in (self.client_srv, self.supplier_srv, self.route_srv, self.refusing_srv, self.slow_srv,
                      self.comeback_srv):
                if s:
                    s.stop()
            self.http.stop()
        failed = [r for r in self.results if r.startswith("FAIL")]
        if failed:
            raise CommandError(f"{len(failed)} of {len(self.results)} checks failed.")
        self.stdout.write(f"Preflight passed: {len(self.results)} checks.")

    def verify(self, ok, what, detail=""):
        self.results.append(f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail else ""))
        return ok

    def until(self, test, wait=None):
        deadline = time.time() + (wait or self.o["wait"])
        while time.time() < deadline:
            got = test()
            if got:
                return got
            time.sleep(0.5)
        return test()

    def bind(self, system_id, password, mode=BIND_TRX, **kw):
        b = PretendBinder(self.o["smpp_host"], self.o["smpp_port"], system_id, password, mode, **kw)
        self.binders.append(b)
        return b

    # ---------- the pretend companies ----------

    def setup(self):
        from core.models import Country, Currency, PaymentTerms, Tenant
        from core.tenancy import use_tenant
        from crm.models import Account, ClientSmsc, HttpEndpoint, HttpUser, SmppUser, Smsc
        from inventory import services
        from inventory.models import BillingGroup, Number
        from sms.models import Message
        from wholesale.models import (ApiKey, BuyRate, Customer, RouteEntry, RoutePlan, SellRate, SmppTestSettings,
                                      Vendor, VendorBind)
        call_command("seed_lookups", verbosity=0)
        tenant, _ = Tenant.objects.get_or_create(name=PORTAL, defaults={"company_name": "Preflight (pretend carriers)"})
        self.tenant = tenant
        held = dict(Number.unscoped.filter(number__in=CANDIDATES).values_list("number", "tenant_id"))
        free = [n for n in CANDIDATES if held.get(n) in (None, tenant.pk)]
        names = ["bind", "smsc", "http", "dead-smsc", "dead-http", "dead-bind", "slow", "slow-http"]
        self.numbers = dict(zip(names, free))
        self.not_ours = ELSEWHERE + self.stamp[-3:]
        uk, gbp = Country.objects.get(name="United Kingdom"), Currency.objects.get(code="GBP")
        with use_tenant(tenant):
            terms = PaymentTerms.objects.order_by("pk").first()

            def acc(title, **kw):
                a, _ = Account.objects.get_or_create(title=title, defaults=kw)
                Account.objects.filter(pk=a.pk).update(**kw)
                a.refresh_from_db()
                return a

            def login(name, account, role, password):
                SmppUser.objects.update_or_create(username=name, defaults=dict(
                    account=account, title=f"Preflight {name}", password=password, role=role, enabled=True, ip=""))

            # Suppliers: one per way in, plus a full-stream one (sends every number on one bind).
            sup = acc("Preflight Supplier (binds to us)", is_supplier=True, send_receipts=True, send_back_smpp="0x0B",
                      sms_onward=False, record_sent_back=True)
            login("pf_sup", sup, SmppUser.SUPPLIER, "pfsup1")
            jas = acc("Preflight Supplier (we bind to them)", is_supplier=True)
            self.smsc, _ = Smsc.objects.update_or_create(account=jas, title="Preflight supplier server", defaults=dict(
                ip=self.me, port=self.supplier_srv.port, username="pfsup", password="pfsup1", enabled=True,
                transceiver=True))
            Smsc.objects.filter(pk=self.smsc.pk).update(needs_push=True)
            hsup = acc("Preflight Supplier (HTTP)", is_supplier=True, send_back_http=404)
            self.key = HttpUser.objects.update_or_create(account=hsup, title="Preflight HTTP", defaults=dict(
                ip="", enabled=True))[0].api_key
            full = acc("Preflight full-stream Supplier", is_supplier=True, send_receipts=True, sms_onward=True,
                       send_back_smpp="0x0B")
            login("pf_full", full, SmppUser.SUPPLIER, "pffull1")

            # Clients: one per way out, and three broken ones that must never hold the others up.
            clients = {
                "bind": acc("Preflight Client (binds to us)", is_client=True, client_kind="numbers"),
                "smsc": acc("Preflight Client (we bind to them)", is_client=True, client_kind="numbers"),
                "http": acc("Preflight Client (HTTP)", is_client=True, client_kind="numbers"),
                "dead-smsc": acc("Preflight broken Client (server down)", is_client=True, client_kind="numbers"),
                "dead-http": acc("Preflight broken Client (URL answers 500)", is_client=True, client_kind="numbers"),
                "dead-bind": acc("Preflight broken Client (never binds)", is_client=True, client_kind="numbers"),
                "slow": acc("Preflight Client (asks us to slow down)", is_client=True, client_kind="numbers"),
                "slow-http": acc("Preflight Client (URL says too many requests)", is_client=True,
                                 client_kind="numbers"),
            }
            login("pf_cli", clients["bind"], SmppUser.CLIENT, "pfcli1")
            login("pf_dead", clients["dead-bind"], SmppUser.CLIENT, "pfdead1")
            ClientSmsc.objects.update_or_create(account=clients["smsc"], title="Preflight client server", defaults=dict(
                host=self.me, port=self.client_srv.port, username="pfcli", password="pfcli1", enabled=True, tps=50))
            ClientSmsc.objects.update_or_create(account=clients["dead-smsc"], title="Preflight dead server", defaults=dict(
                host=self.me, port=self.dead_port, username="pfdead", password="pfdead1", enabled=True, tps=50))
            ClientSmsc.objects.update_or_create(account=clients["slow"], title="Preflight slow server", defaults=dict(
                host=self.me, port=self.slow_srv.port, username="pfslow", password="pfslow1", enabled=True, tps=50))
            HttpEndpoint.objects.update_or_create(account=clients["slow-http"], title="Preflight slow endpoint",
                                                  defaults=dict(url=f"http://{self.me}:{self.http.port}/slow",
                                                                method="POST", enabled=True))
            HttpEndpoint.objects.update_or_create(account=clients["http"], title="Preflight endpoint", defaults=dict(
                url=f"http://{self.me}:{self.http.port}/sms", method="POST", enabled=True))
            HttpEndpoint.objects.update_or_create(account=clients["dead-http"], title="Preflight broken endpoint",
                                                  defaults=dict(url=f"http://{self.me}:{self.http.port}/fail",
                                                                method="POST", enabled=True))

            g, _ = BillingGroup.objects.get_or_create(supplier=sup, title="Preflight UK", defaults=dict(
                routing_type="both", country=uk, currency=gbp))
            services.add_numbers(g, list(self.numbers.values()))
            for name, number in self.numbers.items():
                n = Number.objects.filter(number=number)
                if not n.filter(allocations__channel="sms", allocations__ends_at__isnull=True,
                                allocations__client=clients[name]).exists():
                    services.allocate(n, clients[name], terms, channels=["sms"])

            # Wholesale: a route that refuses everything (tried first), and one that works.
            sender = acc("Preflight sender", is_supplier=True)
            ok_route = acc("Preflight route Client", is_client=True, client_kind="route")
            bad_route = acc("Preflight refusing route", is_client=True, client_kind="route")
            for r, srv, user in ((ok_route, self.route_srv, "pfroute"), (bad_route, self.refusing_srv, "pfbad")):
                Vendor.objects.update_or_create(account=r, defaults={"enabled": True})
                BuyRate.objects.update_or_create(account=r, country=uk, network=None, defaults={"rate": Decimal("0.010")})
                VendorBind.objects.update_or_create(account=r, title=f"Preflight {user} server", defaults=dict(
                    host=self.me, port=srv.port, username=user, password="pfrte1", enabled=True, tps=50))
            plan, _ = RoutePlan.objects.get_or_create(title="Preflight failover", defaults={"mode": RoutePlan.PRIORITY})
            RoutePlan.objects.filter(pk=plan.pk).update(mode=RoutePlan.PRIORITY, min_delivery_pct=0)
            for r, prio in ((bad_route, 1), (ok_route, 2)):
                RouteEntry.objects.update_or_create(plan=plan, vendor=r, country=uk, network=None,
                                                    defaults={"priority": prio})
            for a in (sender, full):
                Customer.objects.get_or_create(account=a, defaults={"enabled": True})
                Customer.objects.filter(account=a).update(enabled=True, balance=Decimal("1000"), route_plan=plan,
                                                          duplicate_minutes=0, daily_limit=None, monthly_limit=None)
                SellRate.objects.update_or_create(account=a, country=uk, network=None, defaults={"rate": Decimal("0.030")})
            login("pf_ws", sender, SmppUser.WHOLESALE, "pfws1")
            SmppTestSettings.objects.update_or_create(smpp_user=SmppUser.objects.get(username="pf_ws"),
                                                      defaults=dict(test_mode=False, tps=100))
            self.api_key = ApiKey.objects.update_or_create(account=sender, title="Preflight API", defaults=dict(
                test_mode=False, tps=100, ip="", enabled=True,
                dlr_url=f"http://{self.me}:{self.http.port}/dlr",
                reply_url=f"http://{self.me}:{self.http.port}/reply"))[0].key

            # Old runs' leftovers must not count as this run's results, nor sit in the queues.
            Message.objects.filter(client__in=clients.values(), status__in=[Message.RECEIVED, Message.FAILED]).update(
                status=Message.NO_ROUTE, last_error="Preflight: left over from an earlier run")

    # ---------- SMS to our numbers ----------

    def send_in(self, way, number, text, kind, ref):
        """One SMS from a Supplier, the given way. Returns the submit_sm answers (SMPP) or HTTP status."""
        if way == "smpp":
            return self.sup.submit("447700900111", number, parts_for(text, kind, ref))
        if way == "jasmin":
            return self.supplier_srv.send("447700900222", number, parts_for(text, kind, ref))
        r = requests.post(f"{self.o['web']}/api/sms/inbound/", data={"to": number, "from": "447700900333",
                                                                     "message": text},
                          headers={"X-Api-Key": self.key}, timeout=15)
        return r.status_code

    def client_got(self, out_way):
        """Texts a Client has received, whole."""
        if out_way == "bind":
            return [t for _, _, t, _ in self.cli.messages()]
        if out_way == "smsc":
            return [t for _, _, t, _ in self.client_srv.received()]
        return [q["params"].get("message", "") for q in self.http.requests if q["path"] == "/sms"]

    def check_numbers(self):
        from sms.models import Message
        self.sup = self.bind("pf_sup", "pfsup1")
        self.verify(self.sup.bind_status == 0, "numbers: Supplier bound to us as transceiver",
                    f"status {self.sup.bind_status}")
        self.cli = self.bind("pf_cli", "pfcli1", BIND_RX)
        self.verify(self.cli.bind_status == 0, "numbers: Client bound to us as receiver", f"status {self.cli.bind_status}")

        # The broken Clients get a full queue first, so a delivery loop stuck on them would show below.
        for name in ("dead-smsc", "dead-http", "dead-bind"):
            for i in range(BROKEN_QUEUE):
                self.send_in("http", self.numbers[name], f"PF{self.stamp} queued for {name} #{i}", "plain", 0)

        if "jasmin" in self.in_ways:
            try:
                call_command("sync_jasmin", verbosity=0)
                self.verify(True, "numbers: our bind to the Supplier pushed to Jasmin (connector, MO route, saved)")
            except Exception as e:  # noqa: BLE001 - shown as the failure
                self.verify(False, "numbers: our bind to the Supplier pushed to Jasmin", f"{type(e).__name__}: {e}")
                self.in_ways.remove("jasmin")
        waits = {"smsc": lambda: [b for b in self.client_srv.binds if b[1] == "pfcli"] and self.client_srv.sessions}
        if "jasmin" in self.in_ways:
            waits["jasmin"] = lambda: [b for b in self.supplier_srv.binds if b[1] == "pfsup"] and self.supplier_srv.sessions
        for name, test in waits.items():
            ok = self.until(test, max(self.o["wait"], 90))
            self.verify(bool(ok), {"smsc": "numbers: we bound to the Client's server",
                                   "jasmin": "numbers: Jasmin bound to the Supplier's server"}[name])
            if not ok and name == "jasmin":
                self.in_ways.remove("jasmin")

        sent, answers, ref = [], {}, int(self.stamp[-2:]) % 200 + 1
        for way in self.in_ways:
            for out in OUT_WAYS:
                for kind in KINDS:
                    tag = f"PF{self.stamp} {way}>{out}"
                    text = text_for(tag, kind)
                    ref = ref % 250 + 1
                    answers[(way, out, kind)] = self.send_in(way, self.numbers[out], text, kind, ref)
                    sent.append((way, out, kind, text))

        def arrived():
            got = {out: self.client_got(out) for out in OUT_WAYS}
            return {(w, o, k): got[o].count(t) for w, o, k, t in sent}
        self.until(lambda: all(n >= 1 for n in arrived().values()))
        time.sleep(2)  # anything sent twice would show up now
        counts = arrived()
        for way, out, kind, text in sent:
            n = counts[(way, out, kind)]
            got = self.client_got(out)
            near = next((t for t in got if t.startswith(f"PF{self.stamp} {way}>{out}") and t != text
                         and (("long" in kind) == (len(t) > 100))), "")
            self.verify(n == 1, f"numbers: {kind} SMS, {WAY_NAMES[way]} -> {OUT_NAMES[out]}: arrived once, unchanged",
                        "" if n == 1 else f"arrived {n} times" + (f"; got {near[:70]!r}" if near and not n else ""))

        # What a Client's platform can take: every PDU one SMS long (160 GSM / 140 bytes UCS-2), long ones
        # in parts with a header, never one oversized message or a message_payload many platforms refuse.
        for out, pdus in (("bind", [m for m in self.cli.delivered if not m["esm_class"] & 0x04]),
                          ("smsc", list(self.client_srv.submits))):
            pdus = [m for m in pdus if m["text"].startswith(f"PF{self.stamp}") or m["part_ref"] is not None]
            big = [m for m in pdus if 0x0424 in m["tlvs"] or
                   len(m["payload"]) > (140 if m["data_coding"] == 8 else 160)]
            self.verify(pdus and not big, f"numbers: {OUT_NAMES[out]}: every PDU fits in one SMS, long ones in parts",
                        f"{len(big)} of {len(pdus)} too long" if big else f"{len(pdus)} PDUs")

        smpp_ids = [mid for (w, o, k), a in answers.items() if w == "smpp" for st, mid in a]
        self.verify(all(st == 0 for (w, o, k), a in answers.items() if w == "smpp" for st, _ in a),
                    "numbers: every submit_sm from the Supplier answered 0x00 with our id",
                    ", ".join(sorted({f"0x{st:02X}" for (w, _, _), a in answers.items() if w == "smpp"
                                      for st, _ in a if st})))
        self.verify(all(a == 200 for (w, _, _), a in answers.items() if w == "http"),
                    "numbers: every HTTP post from the Supplier answered 200")
        rec = self.until(lambda: set(smpp_ids) <= set(self.sup.receipts()) and self.sup.receipts(), 30) or {}
        missing = [i for i in smpp_ids if i not in rec]
        not_ok = [f"{i}:{rec[i]}" for i in smpp_ids if i in rec and rec[i] != "DELIVRD"]
        self.verify(not missing and not not_ok, "numbers: Supplier got a DELIVRD receipt for every part, with our ids",
                    f"{len(smpp_ids) - len(missing)}/{len(smpp_ids)} receipts" + (f", not DELIVRD: {not_ok[:3]}" if not_ok else ""))

        # Numbers that aren't ours go back to the Supplier so they can route them elsewhere.
        a = self.sup.submit("447700900111", self.not_ours, [(0, 0, b"not ours")])
        self.verify(a[0][0] == 0x0B, "numbers: SMS to a number that isn't ours sent back over SMPP with 0x0B",
                    f"got {a[0][0] if a[0][0] is None else hex(a[0][0])}")
        st = self.send_in("http", self.not_ours, "not ours", "plain", 0)
        self.verify(st == 404, "numbers: SMS to a number that isn't ours sent back over HTTP with 404", f"HTTP {st}")

        # The broken Clients: their SMS wait for them with a real reason, and nobody else waited (above).
        for name, code in (("dead-smsc", None), ("dead-http", "http:500"), ("dead-bind", None)):
            qs = Message.unscoped.filter(destination=self.numbers[name], body__startswith=f"PF{self.stamp} queued")
            n = qs.count()
            if code:
                bad = self.until(lambda: qs.filter(status=Message.FAILED, client_code__startswith=code).exists(), 60)
                self.verify(n == BROKEN_QUEUE and bad, f"numbers: broken Client ({name}) keeps its {BROKEN_QUEUE} SMS "
                            f"queued, marked failed with a real code ({code}...)",
                            f"{n} kept, codes {sorted(set(qs.values_list('client_code', flat=True)))[:4]}")
            else:
                self.verify(n == BROKEN_QUEUE and not qs.filter(status=Message.FORWARDED).exists(),
                            f"numbers: SMS for a Client that can't be reached ({name}) wait for them ({n} kept)")
        # ...but not for ever: after SMS_DELIVERY_TIMEOUT_HOURS the worker gives up and the Supplier hears back.
        from django.conf import settings
        from datetime import timedelta
        from django.utils import timezone
        a = self.sup.submit("447700900222", self.numbers["dead-bind"], [(0, 0, f"PF{self.stamp} too old".encode())])
        if a[0][0] == 0 and settings.SMS_DELIVERY_TIMEOUT_HOURS > 0:
            mid = a[0][1]
            Message.unscoped.filter(uuid=mid).update(
                received_at=timezone.now() - timedelta(hours=settings.SMS_DELIVERY_TIMEOUT_HOURS, minutes=5))
            got = self.until(lambda: self.sup.receipts().get(mid), 150)
            m = Message.unscoped.filter(uuid=mid).first()
            self.verify(got == "EXPIRED" and m and m.client_code == "net:expired",
                        "numbers: an SMS no Client takes in time is given up, and the Supplier gets EXPIRED",
                        f"receipt {got!r}, record {m.status if m else '-'} {m.client_code if m else ''}")
        from crm.models import ClientSmsc
        dead = ClientSmsc.unscoped.filter(title="Preflight dead server").first()
        self.verify(bool(dead and not dead.bound and dead.last_error),
                    "numbers: the down Client server shows as down, with the reason",
                    dead.last_error[:80] if dead else "")

    # ---------- wholesale (numbers that aren't ours) ----------

    def check_wholesale(self):
        from wholesale.models import OutboundMessage as M, Reply
        ws = self.ws = self.bind("pf_ws", "pfws1")
        self.verify(ws.bind_status == 0, "wholesale: sender bound to us", f"status {ws.bind_status}")
        full = self.bind("pf_full", "pffull1")
        self.verify(full.bind_status == 0, "wholesale: full-stream Supplier bound to us", f"status {full.bind_status}")
        bound = self.until(lambda: [b for b in self.route_srv.binds if b[1] == "pfroute"] and
                           [b for b in self.refusing_srv.binds if b[1] == "pfbad"], max(self.o["wait"], 60))
        self.verify(bool(bound), "wholesale: router bound to both route Clients' servers",
                    f"{self.route_srv.binds} {self.refusing_srv.binds}")

        sent, ids, ref = [], {}, int(self.stamp[-2:]) % 200 + 1
        for who, b in (("sender", ws), ("full-stream", full)):
            for kind in KINDS:
                text = text_for(f"PF{self.stamp} {who}", kind)
                ref = ref % 250 + 1
                ids[(who, kind)] = b.submit("PFShop", self.not_ours, parts_for(text, kind, ref))
                sent.append((who, kind, text))
        api_texts = {}
        for kind in ("plain", "long-unicode"):
            text = text_for(f"PF{self.stamp} api", kind)
            r = requests.post(f"{self.o['web']}/api/wholesale/send/", data={"to": self.not_ours, "from": "PFShop",
                                                                            "text": text},
                              headers={"X-Api-Key": self.api_key}, timeout=15)
            api_texts[kind] = (text, r.status_code, (r.json() if r.headers.get("content-type", "").startswith(
                "application/json") else {}).get("ids", []))
            sent.append(("api", kind, text))

        for (who, kind), a in ids.items():
            self.verify(all(st == 0 and mid for st, mid in a), f"wholesale: {who}'s {kind} SMS accepted (0x00)",
                        ", ".join(f"0x{st:02X}" if st is not None else "no answer" for st, _ in a))
        for kind, (_, st, got) in api_texts.items():
            self.verify(st == 200 and got, f"wholesale: HTTP API {kind} SMS accepted", f"HTTP {st}")

        def at_route():
            texts = [t for _, _, t, _ in self.route_srv.received()]
            return {(w, k): texts.count(t) for w, k, t in sent}
        self.until(lambda: all(at_route().values()))
        counts = at_route()
        for who, kind, text in sent:
            n = counts[(who, kind)]
            if n != 1 and kind in ("long", "long-unicode"):
                parts = [(m["part_ref"], m["part_num"], m["part_total"])
                         for m in list(self.route_srv.submits) if m["part_ref"] is not None]
                self.stdout.write(f"{who} {kind}: route parts (part_ref, part_num, part_total) {parts}")
            self.verify(n == 1, f"wholesale: {who}'s {kind} SMS reached the route Client once, unchanged",
                        "" if n == 1 else f"arrived {n} times")
        tried = [t for _, _, t, _ in self.refusing_srv.received() if t.startswith(f"PF{self.stamp}")]
        self.verify(bool(tried), "wholesale: the refusing route was tried first (priority 1) and refused with 0x45",
                    f"{len(tried)} refused there")

        for who, b in (("sender", ws), ("full-stream", full)):
            want = [mid for (w, _), a in ids.items() if w == who for _, mid in a if mid]
            rec = self.until(lambda: set(want) <= set(b.receipts()) and b.receipts(), 45) or {}
            missing = [i for i in want if i not in rec]
            self.verify(not missing and all(rec[i] == "DELIVRD" for i in want if i in rec),
                        f"wholesale: {who} got a DELIVRD receipt for every part, with our ids",
                        f"{len(want) - len(missing)}/{len(want)}")
        api_ids = [i for _, _, got in api_texts.values() for i in got]
        cb = self.until(lambda: {q["params"].get("id") for q in self.http.requests if q["path"] == "/dlr"} >= set(api_ids)
                        and api_ids, 60)
        self.verify(bool(cb), "wholesale: HTTP API receipts posted to the sender's callback URL",
                    f"{len([q for q in self.http.requests if q['path'] == '/dlr'])} callbacks for {len(api_ids)} parts")

        # A handset replies to the sender's message: it must reach the sender's bind.
        reply = f"PF{self.stamp} reply STOP"
        self.route_srv.send(self.not_ours, "PFShop", [(0, 0, gsm_encode(reply))])
        # It belongs to whoever sent to that handset last from that sender ID: here the HTTP API sender,
        # so it goes to their Replies URL.
        got = self.until(lambda: [t for _, _, t, _ in ws.messages() + full.messages() if t == reply] +
                         [q for q in self.http.requests if q["path"] == "/reply" and reply in q["params"].values()], 45)
        last = Reply.unscoped.order_by("-pk").first()
        self.verify(bool(got), "wholesale: a handset's reply reached the sender (their Replies URL)",
                    "" if got else f"last reply: {last.state if last else 'none stored'} {last.error if last else ''}")
        stuck = M.unscoped.filter(customer__title__startswith="Preflight", body__startswith=f"PF{self.stamp}",
                                  status=M.QUEUED).count()
        self.verify(stuck == 0, "wholesale: nothing left queued", f"{stuck} still queued")

    # ---------- things going wrong ----------

    def check_faults(self):
        from crm.models import ClientSmsc
        from sms.models import Message
        tag = f"PF{self.stamp} fault"

        # Wrong logins are refused with the codes carriers' platforms understand.
        for user, pw, want, what in (("pf_sup", "wrongpw", 0x0E, "wrong password"),
                                     ("pf_nobody", "x", 0x0F, "unknown login")):
            b = self.bind(user, pw)
            self.verify(b.bind_status == want, f"faults: {what} refused with 0x{want:02X}",
                        f"got {b.bind_status if b.bind_status is None else hex(b.bind_status)}")

        # A Client that answers "slow down" for its first 5 SMS.
        self.until(lambda: [b for b in self.slow_srv.binds if b[1] == "pfslow"] and self.slow_srv.sessions,
                   max(self.o["wait"], 60))
        slow = [text_for(f"{tag} slow #{i}", "plain") for i in range(10)]
        started = time.time()
        for t in slow:
            self.send_in("http", self.numbers["slow"], t, "plain", 0)
        got = self.until(lambda: all(t in [x for _, _, x, _ in self.slow_srv.received()] for t in slow))
        took = time.time() - started
        texts = [x for _, _, x, _ in self.slow_srv.received()]
        self.verify(bool(got) and all(texts.count(t) == 1 for t in slow),
                    "faults: a Client that answers 'slow down' (0x58) still gets every SMS, once",
                    f"{sum(t in texts for t in slow)}/10 arrived, {self.slow_srv.throttled} slow-downs")
        self.verify(bool(got) and took < 30, "faults: SMS asked to slow down are tried again within seconds, not minutes",
                    f"last one arrived after {took:.0f} s" if got else "not all arrived")

        # A Client's URL that answers 429 "too many requests" to its first 4 SMS.
        slow = [f"{tag} 429 #{i}" for i in range(6)]
        started = time.time()
        for t in slow:
            self.send_in("http", self.numbers["slow-http"], t, "plain", 0)

        def at_slow():
            return [q["params"].get("message") for q in self.http.requests if q["path"] == "/slow"]
        got = self.until(lambda: all(t in at_slow() for t in slow))
        took = time.time() - started
        self.verify(bool(got) and all(at_slow().count(t) == 1 for t in slow) and took < 30,
                    "faults: a Client URL answering 429 'too many requests' gets every SMS once, within seconds",
                    f"{sum(t in at_slow() for t in slow)}/6 in {took:.0f} s, {self.http.state['slowed']} x 429")

        # The Client that never bound binds at last, and answers "slow down" for its first 3 SMS.
        waiting = list(Message.unscoped.filter(destination=self.numbers["dead-bind"],
                                               status__in=[Message.RECEIVED, Message.FAILED])
                       .exclude(last_error__startswith="Preflight").exclude(client_code="net:expired")
                       .values_list("body", flat=True))
        extra = [f"{tag} late bind #{i}" for i in range(5)]
        for t in extra:
            self.send_in("http", self.numbers["dead-bind"], t, "plain", 0)
        late = self.bind("pf_dead", "pfdead1", BIND_RX, throttle_first=3)
        want = waiting + extra
        got = self.until(lambda: all(t in {x for _, _, x, _ in late.messages()} for t in want))
        texts = [x for _, _, x, _ in late.messages()]
        twice = [t for t in want if texts.count(t) > 1]
        self.verify(bool(got) and not twice and late.throttled == 3,
                    f"faults: a Client that binds late, saying 'slow down' at first, gets all {len(want)} SMS "
                    "waiting for it, once each",
                    f"{sum(t in texts for t in want)}/{len(want)} arrived, {late.throttled} slow-downs"
                    + (f", {len(twice)} twice" if twice else ""))

        # The down Client's server comes back: everything queued for it arrives, once each.
        queued = list(Message.unscoped.filter(destination=self.numbers["dead-smsc"],
                                              status__in=[Message.RECEIVED, Message.FAILED])
                      .exclude(last_error__startswith="Preflight").exclude(client_code="net:expired")
                       .values_list("body", flat=True))
        extra = [f"{tag} comeback #{i}" for i in range(5)]
        for t in extra:
            self.send_in("http", self.numbers["dead-smsc"], t, "plain", 0)
        want = queued + extra
        from sms.pretend_carrier import PretendSmpp
        self.comeback_srv = PretendSmpp(tag="B", port=self.dead_port).start()
        got = self.until(lambda: all(t in {x for _, _, x, _ in self.comeback_srv.received()} for t in want),
                         self.o["wait"] + 90)
        texts = [x for _, _, x, _ in self.comeback_srv.received()]
        twice = [t for t in want if texts.count(t) > 1]
        self.verify(bool(got) and not twice, f"faults: a Client server that comes back gets all {len(want)} SMS "
                    "queued while it was down, once each",
                    f"{sum(t in texts for t in want)}/{len(want)} arrived" + (f", {len(twice)} twice" if twice else ""))
        dead = ClientSmsc.unscoped.filter(title="Preflight dead server").first()
        self.verify(bool(dead and dead.bound), "faults: and it shows as up again")

        # A route that sends the receipt before answering the submit_sm.
        self.route_srv.receipt_first = True
        # Receipts go to any of the sender's binds that can take them, so use the one already open, if any.
        ws = getattr(self, "ws", None) or self.bind("pf_ws", "pfws1")
        ids = []
        for i in range(3):
            ids += [mid for st, mid in ws.submit("PFShop", self.not_ours, [(0, 0, gsm_encode(f"{tag} early #{i}"))])]
        rec = self.until(lambda: set(ids) <= set(ws.receipts()) and ws.receipts(), 60) or {}
        self.route_srv.receipt_first = False
        self.verify(all(rec.get(i) == "DELIVRD" for i in ids),
                    "faults: a route's receipt that arrives before its submit_sm_resp still reaches the sender",
                    f"{sum(i in rec for i in ids)}/{len(ids)}")

    # ---------- the other ways Suppliers send ----------

    def check_variants(self):
        import struct
        tag = f"PF{self.stamp} variant"
        to = self.numbers["http"]
        if getattr(self, "sup", None):
            self.sup.close()  # receipts must have only the receiver bind to go to
        tx = self.bind("pf_sup", "pfsup1", 0x02)
        rx = self.bind("pf_sup", "pfsup1", BIND_RX)
        self.verify(tx.bind_status == 0 and rx.bind_status == 0,
                    "variants: Supplier bound twice, as transmitter and as receiver", f"{tx.bind_status} {rx.bind_status}")
        texts, ids = {}, []

        def send(name, text, parts, binder=tx, dest=to):
            texts[name] = text
            for st, mid in binder.submit("447700900111", dest, parts):
                ids.append(mid)
                if st != 0:
                    self.verify(False, f"variants: {name} accepted", f"0x{st:02X}")

        send("plain over a transmitter bind", f"{tag} tx", [(0, 0, gsm_encode(f"{tag} tx"))])
        long_text = (f"{tag} sar " + "lorem ipsum dolor sit amet " * 8).strip()
        sar = [(0, 0, gsm_encode(long_text[i:i + 153])) for i in range(0, len(long_text), 153)]
        sar_tlvs = [struct.pack(">HHH", 0x020C, 2, 0x1234) + struct.pack(">HHB", 0x020E, 1, len(sar))
                    + struct.pack(">HHB", 0x020F, 1, i + 1) for i in range(len(sar))]
        texts["long SMS marked with sar_ TLVs"] = long_text
        from sms.pretend_carrier import SUBMIT_SM, message_body
        for (dc, esm, sm), tlv in zip(sar, sar_tlvs):
            st, body = tx.request(SUBMIT_SM, message_body("447700900111", to, sm, dc, esm, 1, tlv))
            ids.append(body.split(b"\0")[0].decode("latin-1") if body else "")
            if st != 0:
                self.verify(False, "variants: long SMS marked with sar_ TLVs accepted", f"0x{st or 0:02X}")
        long16 = (f"{tag} ref16 " + "consectetur adipiscing elit " * 7).strip()
        chunks = [long16[i:i + 152] for i in range(0, len(long16), 152)]
        send("long SMS with a 16-bit reference", long16,
             [(0, 0x40, bytes([6, 8, 4, 0x12, 0x34, len(chunks), i + 1]) + gsm_encode(c)) for i, c in enumerate(chunks)])
        for prefix in ("+", "00"):
            send(f"recipient written {prefix}44...", f"{tag} {prefix}44", [(0, 0, gsm_encode(f"{tag} {prefix}44"))],
                 dest=prefix + to)

        def got():
            have = [q["params"].get("message", "") for q in self.http.requests if q["path"] == "/sms"]
            return {k: have.count(t) for k, t in texts.items()}
        self.until(lambda: all(got().values()))
        for name, n in got().items():
            self.verify(n == 1, f"variants: {name}: reached the Client once, unchanged", f"arrived {n} times")
        rec = self.until(lambda: set(ids) <= set(rx.receipts()) and rx.receipts(), 45) or {}
        self.verify(all(rec.get(i) == "DELIVRD" for i in ids),
                    "variants: receipts came back on the Supplier's receiver bind", f"{sum(i in rec for i in ids)}/{len(ids)}")
