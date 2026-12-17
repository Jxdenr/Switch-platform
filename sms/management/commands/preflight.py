"""Run every way of connecting end to end against a pretend carrier, before a real carrier uses it.

Each new carrier so far found a problem nobody had hit, because it was the first live connection of its
kind and the test copy can't connect to real carriers (docs/connection-lessons.md). This closes that gap:
a pretend Supplier/Client (sms/pretend_carrier.py) runs inside this container, and the real services
(web, worker, smpp, router, Jasmin) connect to it exactly as they would to a carrier.

    docker compose exec -T web python manage.py preflight                 # every type
    docker compose exec -T web python manage.py preflight --only jasmin   # one type

Types (names for --only):
  http-in      Supplier posts SMS to us over HTTP (and a number that isn't ours gets 404)
  http-out     we post each SMS to a Client's URL (needs the worker service)
  client-smsc  we bind to a Client's server and push their SMS (needs the smpp service)
  jasmin       we bind to a Supplier's server through Jasmin; a Unicode SMS from them must arrive intact
  route        a sender's SMS goes out through the router to a wholesale route Client, receipt comes back
               (needs the smpp and router services)
They-bind-to-us SMPP is covered by `manage.py smoke_test`, calls by scripts/voice-test-call.sh.

Refuses on the live copy. Prints one PASS/FAIL line per check and exits non-zero if any failed.
"""
import socket
import time
from decimal import Decimal

import requests
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

PORTAL = "Preflight"
CANDIDATES = [f"447700986{i:03d}" for i in range(1000)]
TYPES = ["http-in", "http-out", "client-smsc", "jasmin", "route"]


class Command(BaseCommand):
    help = "End-to-end check of every connection type against a pretend carrier (test and local copies only)."

    def add_arguments(self, p):
        p.add_argument("--only", help="Comma-separated types: " + ", ".join(TYPES))
        p.add_argument("--web", default="http://localhost:8000", help="This copy's web address, from here.")
        p.add_argument("--smpp-host", default="smpp")
        p.add_argument("--smpp-port", type=int, default=settings.SMPP_SERVER_PORT)
        p.add_argument("--advertise", help="Address the other services reach this container on "
                                           "(default: this container's own IP).")
        p.add_argument("--wait", type=int, default=75, help="Seconds to wait for each thing to arrive.")

    def handle(self, *a, **o):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: preflight only runs on test and local copies.")
        only = [t.strip() for t in (o["only"] or ",".join(TYPES)).split(",") if t.strip()]
        bad = [t for t in only if t not in TYPES]
        if bad:
            raise CommandError(f"Unknown type(s) {bad}. Use: {', '.join(TYPES)}")
        from sms.pretend_carrier import PretendHttp, PretendSmpp
        self.o, self.results = o, []
        self.me = o["advertise"] or socket.gethostbyname(socket.gethostname())
        self.http = PretendHttp().start()
        self.client_srv = PretendSmpp().start()   # a Client's server we bind to
        self.supplier_srv = PretendSmpp().start()  # a Supplier's server we bind to (Jasmin)
        self.route_srv = PretendSmpp().start()     # a wholesale route Client's server (router)
        self.stamp = time.strftime("%H%M%S")
        try:
            self.setup()
            for t in only:
                try:
                    getattr(self, "check_" + t.replace("-", "_"))()
                except Exception as e:  # one type failing must not hide the others' results
                    self.verify(False, f"{t}: crashed", f"{type(e).__name__}: {e}")
        finally:
            for line in self.results:
                self.stdout.write(line)
            for s in (self.client_srv, self.supplier_srv, self.route_srv):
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

    # ---------- the pretend companies ----------

    def setup(self):
        from core.models import Country, Currency, PaymentTerms, Tenant
        from core.tenancy import use_tenant
        from crm.models import Account, ClientSmsc, HttpEndpoint, HttpUser, SmppUser, Smsc
        from inventory import services
        from inventory.models import BillingGroup, Number
        from wholesale.models import BuyRate, Customer, SellRate, SmppTestSettings, Vendor, VendorBind
        call_command("seed_lookups", verbosity=0)
        tenant, _ = Tenant.objects.get_or_create(name=PORTAL, defaults={"company_name": "Preflight (pretend carriers)"})
        held = dict(Number.unscoped.filter(number__in=CANDIDATES).values_list("number", "tenant_id"))
        free = [n for n in CANDIDATES if held.get(n) in (None, tenant.pk)]
        self.n_http, self.n_smsc, self.n_none = free[0], free[1], next(n for n in CANDIDATES if n not in held and
                                                                         n not in free[:2])
        uk, gbp = Country.objects.get(name="United Kingdom"), Currency.objects.get(code="GBP")
        with use_tenant(tenant):
            terms = PaymentTerms.objects.order_by("pk").first()

            def acc(title, **kw):
                a, _ = Account.objects.get_or_create(title=title, defaults=kw)
                Account.objects.filter(pk=a.pk).update(**kw)
                a.refresh_from_db()
                return a
            sup = acc("Preflight Supplier", is_supplier=True, send_back_smpp="0x0B", send_back_http=404)
            cli_http = acc("Preflight Client (HTTP)", is_client=True)
            cli_smsc = acc("Preflight Client (we bind to them)", is_client=True)
            route = acc("Preflight route Client", is_client=True, client_kind="route")
            sender = acc("Preflight sender", is_supplier=True)

            g, _ = BillingGroup.objects.get_or_create(supplier=sup, title="Preflight UK", defaults=dict(
                routing_type="both", country=uk, currency=gbp))
            services.add_numbers(g, [self.n_http, self.n_smsc])
            for number, client in ((self.n_http, cli_http), (self.n_smsc, cli_smsc)):
                n = Number.objects.filter(number=number)
                if not n.filter(allocations__channel="sms", allocations__ends_at__isnull=True).exists():
                    services.allocate(n, client, terms, channels=["sms"])

            self.key = HttpUser.objects.update_or_create(account=sup, title="Preflight HTTP", defaults=dict(
                ip="", enabled=True))[0].api_key
            HttpEndpoint.objects.update_or_create(account=cli_http, title="Preflight endpoint", defaults=dict(
                url=f"http://{self.me}:{self.http.port}/sms", method="POST", enabled=True))
            ClientSmsc.objects.update_or_create(account=cli_smsc, title="Preflight client server", defaults=dict(
                host=self.me, port=self.client_srv.port, username="pfcli", password="pfcli1", enabled=True, tps=10))
            self.smsc, _ = Smsc.objects.update_or_create(account=sup, title="Preflight supplier server", defaults=dict(
                ip=self.me, port=self.supplier_srv.port, username="pfsup", password="pfsup1", enabled=True,
                transceiver=True))
            Smsc.objects.filter(pk=self.smsc.pk).update(needs_push=True)

            Customer.objects.get_or_create(account=sender, defaults={"enabled": True})
            Customer.objects.filter(account=sender).update(enabled=True, balance=Decimal("100"))
            SellRate.objects.update_or_create(account=sender, country=uk, network=None,
                                              defaults={"rate": Decimal("0.030")})
            Vendor.objects.update_or_create(account=route, defaults={"enabled": True})
            BuyRate.objects.update_or_create(account=route, country=uk, network=None, defaults={"rate": Decimal("0.010")})
            VendorBind.objects.update_or_create(account=route, title="Preflight route server", defaults=dict(
                host=self.me, port=self.route_srv.port, username="pfroute", password="pfrte1", enabled=True))
            u, _ = SmppUser.objects.update_or_create(username="pf_ws", defaults=dict(
                account=sender, title="Preflight sender", password="pfws1", role=SmppUser.WHOLESALE, enabled=True, ip=""))
            SmppTestSettings.objects.update_or_create(smpp_user=u, defaults=dict(test_mode=False, tps=50))

    # ---------- the checks ----------

    def post_in(self, to, text):
        return requests.post(f"{self.o['web']}/api/sms/inbound/", data={"to": to, "from": "447700900111",
                                                                          "message": text}, headers={"X-Api-Key": self.key},
                             timeout=15)

    def check_http_in(self):
        r = self.post_in(self.n_http, f"Preflight http-in {self.stamp}")
        self.verify(r.status_code == 200 and r.json().get("routed"), "http-in: Supplier's SMS to our number taken and routed",
                    f"HTTP {r.status_code} {r.text[:120]}")
        r = self.post_in(self.n_none, "not ours")
        self.verify(r.status_code == 404, "http-in: number that isn't ours sent back with 404", f"HTTP {r.status_code}")

    def check_http_out(self):
        text = f"Preflight http-out {self.stamp}"
        self.post_in(self.n_http, text)
        got = self.until(lambda: [q for q in self.http.requests if q["params"].get("message") == text])
        self.verify(bool(got), "http-out: Client's URL got the SMS (worker service)",
                    f"{len(self.http.requests)} request(s) seen")

    def check_client_smsc(self):
        text = f"Preflight client-smsc {self.stamp}"
        self.post_in(self.n_smsc, text)
        bound = self.until(lambda: [b for b in self.client_srv.binds if b[1] == "pfcli"])
        self.verify(bool(bound), "client-smsc: we bound to the Client's server")
        got = self.until(lambda: [s for s in self.client_srv.submits if text.encode() in s["payload"]])
        self.verify(bool(got), "client-smsc: Client's server got the SMS as submit_sm (smpp service)",
                    f"{len(self.client_srv.submits)} submit_sm seen")
        from sms.models import Message
        done = self.until(lambda: Message.unscoped.filter(body=text, status=Message.FORWARDED).exists(), 15)
        self.verify(done, "client-smsc: SMS recorded as passed to the Client")

    def check_jasmin(self):
        from sms.models import Message
        try:
            call_command("sync_jasmin", verbosity=0)
        except Exception as e:  # noqa: BLE001 - shown as the failure
            self.verify(False, "jasmin: our bind pushed to Jasmin", f"{type(e).__name__}: {e}")
            return
        self.verify(True, "jasmin: our bind pushed to Jasmin (connector, MO route, persist)")
        bound = self.until(lambda: [b for b in self.supplier_srv.binds if b[1] == "pfsup"] and self.supplier_srv.sessions,
                           max(self.o["wait"], 90))
        if not self.verify(bool(bound), "jasmin: Jasmin bound to the Supplier's server"):
            return
        text = f"Preflight ✓ مرحبا 你好 {self.stamp}"
        self.supplier_srv.send_sms("447700900222", self.n_http, text, ucs2=True)
        msg = self.until(lambda: Message.unscoped.filter(smsc_id=self.smsc.pk, body=text).first())
        last = Message.unscoped.filter(smsc_id=self.smsc.pk).order_by("-pk").first()
        self.verify(bool(msg), "jasmin: Unicode SMS from the Supplier's server arrived intact",
                    "" if msg else f"last from this bind: {last.body[:40]!r}" if last else "nothing arrived")
        acked = self.until(lambda: any(st == 0 for _, st in self.supplier_srv.answered), 10)
        self.verify(acked, "jasmin: Jasmin answered the Supplier's deliver_sm with 0x00")
        if "http-out" in (self.o["only"] or ",".join(TYPES)):
            got = self.until(lambda: [q for q in self.http.requests if q["params"].get("message") == text])
            self.verify(bool(got), "jasmin: the same SMS reached the Client's URL intact")

    def check_route(self):
        import smpplib.client
        text = f"Preflight route {self.stamp}"
        got = []
        c = smpplib.client.Client(self.o["smpp_host"], self.o["smpp_port"], timeout=self.o["wait"],
                                  allow_unknown_opt_params=True)
        c.set_message_received_handler(lambda pdu: got.append(pdu))
        c.connect()
        c.bind_transceiver(system_id="pf_ws", password="pfws1")
        resp = []
        c.set_message_sent_handler(lambda pdu: resp.append(pdu))
        c.send_message(source_addr_ton=5, source_addr="PreflShop", dest_addr_ton=1, destination_addr=self.n_none,
                       short_message=text.encode(), data_coding=0, registered_delivery=1)
        c.read_once()
        self.verify(bool(resp) and resp[0].status == 0, "route: sender's SMS accepted (0x00)",
                    hex(resp[0].status) if resp else "no answer")
        sent = self.until(lambda: [s for s in self.route_srv.submits if text.encode() in s["payload"]])
        self.verify(bool(sent), "route: router passed it to the route Client's server (router service)",
                    f"{len(self.route_srv.submits)} submit_sm seen, binds {self.route_srv.binds}")
        deadline = time.time() + self.o["wait"]
        while not got and time.time() < deadline:
            try:
                c.read_once()
            except Exception:  # noqa: BLE001 - read timeout: keep waiting until the deadline
                pass
        self.verify(bool(got) and b"stat:DELIVRD" in (got[0].short_message or b""),
                    "route: sender got the DELIVRD receipt back", f"{len(got)} deliver_sm: {[(g.short_message or b'')[:90] for g in got]}")
        try:
            c.unbind()
            c.disconnect()
        except Exception:  # noqa: BLE001
            pass
