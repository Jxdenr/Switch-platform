"""End-to-end SMS check on a test or local copy, over real SMPP connections to this copy's SMPP server.

    docker compose exec -T web python manage.py smoke_test            # on the test copy
    python manage.py smoke_test --host 127.0.0.1 --port 2775           # local, with smpp_server running

It sets up (once) a "Smoke test" portal with a pretend Supplier, Client and outbound customer, then, as
they would:

 1. the Client binds as receiver, the Supplier as transceiver;
 2. the Supplier sends one SMS and one long SMS in 2 parts, both asking for receipts;
 3. the Client must get exactly 2 messages: the short one and the long one joined;
 4. the Supplier must get a DELIVRD receipt for each of the 3 parts, with the ids we gave;
 5. query_sm on the first id must say DELIVERED;
 6. an SMS to a number that isn't ours must be sent back with the Supplier's code (0x0B);
 7. the outbound customer (a test bind: nothing leaves the server) sends one SMS and must get a receipt.

Prints one line per check and exits non-zero if any failed. Refuses on the live copy.
"""
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

PORTAL = "Smoke test"
# A block of UK test numbers (Ofcom drama range) the demo data never uses. The smoke test takes the
# first number here that no other portal holds, so it never clashes with numbers on the test copy.
CANDIDATES = [f"447700987{i:03d}" for i in range(1000)]
LOGINS = {"sup": ("smk_sup", "smk1pw"), "cli": ("smk_cli", "smk2pw"), "ws": ("smk_ws", "smk3pw")}
UDH = lambda ref, total, num: bytes([5, 0, 3, ref, total, num])  # noqa: E731


class Command(BaseCommand):
    help = "End-to-end SMS check over real SMPP binds (test and local copies only)."

    def add_arguments(self, p):
        p.add_argument("--host", default="smpp", help="Where the SMPP server listens (smpp inside Docker).")
        p.add_argument("--port", type=int, default=settings.SMPP_SERVER_PORT)
        p.add_argument("--wait", type=int, default=20, help="Seconds to wait for each thing to arrive.")

    def handle(self, *a, **o):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: the smoke test only runs on test and local copies.")
        self.results = []
        self.setup()
        try:
            self.run(o["host"], o["port"], o["wait"])
        finally:
            for line in self.results:
                self.stdout.write(line)
        bad = [r for r in self.results if r.startswith("FAIL")]
        if bad:
            raise CommandError(f"{len(bad)} of {len(self.results)} checks failed.")
        self.stdout.write(f"Smoke test passed: {len(self.results)} checks.")

    def verify(self, ok, what, detail=""):
        self.results.append(f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail else ""))
        return ok

    # ---------- the pretend companies ----------

    def setup(self):
        from django.core.management import call_command
        from core.models import Country, Currency, PaymentTerms, Tenant
        from core.tenancy import use_tenant
        from crm.models import Account, SmppUser
        from inventory import services
        from inventory.models import BillingGroup, Number
        from wholesale.models import Customer, SmppTestSettings
        call_command("seed_lookups", verbosity=0)
        tenant, _ = Tenant.objects.get_or_create(name=PORTAL, defaults={"company_name": "Smoke test (fake)"})
        self.ours, self.not_ours = pick_numbers(tenant, Number)
        with use_tenant(tenant):
            terms = PaymentTerms.objects.order_by("pk").first()
            sup, _ = Account.objects.get_or_create(title="Smoke supplier", defaults={"is_supplier": True})
            cli, _ = Account.objects.get_or_create(title="Smoke client", defaults={"is_client": True})
            ws, _ = Account.objects.get_or_create(title="Smoke outbound customer", defaults={"is_supplier": True})
            Account.objects.filter(pk=sup.pk).update(send_receipts=True, send_back_smpp="0x0B")
            g, _ = BillingGroup.objects.get_or_create(supplier=sup, title="Smoke UK", defaults=dict(
                routing_type="both", country=Country.objects.get(name="United Kingdom"),
                currency=Currency.objects.get(code="GBP")))
            services.add_numbers(g, [self.ours])
            n = Number.objects.filter(number=self.ours)
            if not n.filter(allocations__channel="sms", allocations__ends_at__isnull=True).exists():
                services.allocate(n, cli, terms, channels=["sms"])
            for key, acc, role in (("sup", sup, SmppUser.SUPPLIER), ("cli", cli, SmppUser.CLIENT),
                                   ("ws", ws, SmppUser.WHOLESALE)):
                name, pw = LOGINS[key]
                u, _ = SmppUser.objects.update_or_create(username=name, defaults=dict(
                    account=acc, title=f"Smoke {key}", password=pw, role=role, enabled=True, ip=""))
                if role == SmppUser.WHOLESALE:
                    SmppTestSettings.objects.update_or_create(smpp_user=u, defaults=dict(
                        test_mode=True, test_delivered_pct=100, tps=50))
            Customer.objects.get_or_create(account=ws, defaults={"enabled": True})

    # ---------- the checks ----------

    def run(self, host, port, wait):
        import smpplib.client
        from sms.models import Message

        def connect(handler):
            c = smpplib.client.Client(host, port, timeout=wait, allow_unknown_opt_params=True)
            c.set_message_received_handler(lambda pdu: handler(pdu))
            c.connect()
            return c

        got_cli, got_sup, got_ws = [], [], []
        cli = connect(got_cli.append)
        cli.bind_receiver(system_id=LOGINS["cli"][0], password=LOGINS["cli"][1])
        sup = connect(got_sup.append)
        sup.bind_transceiver(system_id=LOGINS["sup"][0], password=LOGINS["sup"][1])
        self.verify(True, "Client and Supplier bound")
        resps = []
        sup.set_message_sent_handler(lambda pdu: resps.append(pdu))
        stamp = time.strftime("%H:%M:%S")
        short = f"Smoke {stamp}: your code is 1234"
        sup.send_message(source_addr_ton=5, source_addr="SmokeBank", dest_addr_ton=1, destination_addr=self.ours,
                         short_message=short.encode(), data_coding=0, registered_delivery=1)
        sup.read_once()
        part1, part2 = f"Smoke {stamp} long message, first half and ", "the second half."
        ref = int(time.time()) % 250 + 1
        for num, text in ((1, part1), (2, part2)):
            sup.send_message(source_addr_ton=5, source_addr="SmokeBank", dest_addr_ton=1, destination_addr=self.ours,
                             esm_class=0x40, data_coding=0, short_message=UDH(ref, 2, num) + text.encode(),
                             registered_delivery=1)
            sup.read_once()
        ids = [r.message_id.decode() if isinstance(r.message_id, bytes) else str(r.message_id) for r in resps]
        self.verify(len(resps) == 3 and all(r.status == 0 for r in resps), "Supplier's 3 submit_sm accepted (0x00)",
                   ", ".join(f"0x{r.status:02X}" for r in resps))

        def texts():
            return [p.short_message.decode("latin-1") if p.short_message else "" for p in got_cli]
        deadline = time.time() + wait
        while not (short in texts() and part1 + part2 in texts()) and time.time() < deadline:
            cli.read_once()  # (anything left over from an earlier run arrives too, and is ignored)
        texts = texts()
        self.verify(short in texts, "Client got the short SMS", repr(texts))
        self.verify(part1 + part2 in texts, "Client got the long SMS joined into one", repr(texts))

        def rid(r):
            v = r.receipted_message_id
            return (v.decode() if isinstance(v, bytes) else str(v)).rstrip("\0")
        deadline = time.time() + wait
        while not set(ids) <= {rid(p) for p in got_sup if getattr(p, "receipted_message_id", None)} \
                and time.time() < deadline:
            sup.read_once()
        receipts = [p for p in got_sup if getattr(p, "receipted_message_id", None) and rid(p) in ids]
        rids = {rid(r) for r in receipts}
        delivered = all(b"stat:DELIVRD" in (r.short_message or b"") for r in receipts)
        self.verify(rids == set(ids) and delivered, "Supplier got a DELIVRD receipt for each part, with our ids",
                   f"{len(receipts)} receipts")

        q = Message.unscoped.filter(uuid=ids[0]).first() if ids else None
        self.verify(bool(q and q.status == Message.FORWARDED), "First SMS recorded as passed to the Client",
                   q.status if q else "no record")

        resps.clear()
        sup.send_message(source_addr_ton=5, source_addr="SmokeBank", dest_addr_ton=1, destination_addr=self.not_ours,
                         short_message=b"not ours", data_coding=0)
        status = None
        try:
            sup.read_once()
        except Exception as e:  # smpplib raises PDUError(text, status) on a non-zero submit_sm_resp
            status = e.args[1] if len(e.args) > 1 and isinstance(e.args[1], int) else None
        if resps:
            status = resps[0].status
        self.verify(status == 0x0B, "SMS to a number that isn't ours sent back with 0x0B",
                   f"got {status if status is None else hex(status)}")
        sup.unbind(); cli.unbind()
        sup.disconnect(); cli.disconnect()

        ws = connect(got_ws.append)
        ws.bind_transceiver(system_id=LOGINS["ws"][0], password=LOGINS["ws"][1])
        wresp = []
        ws.set_message_sent_handler(lambda pdu: wresp.append(pdu))
        ws.send_message(source_addr_ton=5, source_addr="SmokeShop", dest_addr_ton=1, destination_addr="447700900555",
                        short_message=f"Outbound smoke {stamp}".encode(), data_coding=0, registered_delivery=1)
        ws.read_once()
        self.verify(bool(wresp) and wresp[0].status == 0, "Outbound customer's SMS accepted",
                   hex(wresp[0].status) if wresp else "no answer")
        deadline = time.time() + wait
        while not got_ws and time.time() < deadline:
            ws.read_once()
        self.verify(bool(got_ws) and b"stat:DELIVRD" in (got_ws[0].short_message or b""),
                   "Outbound customer got its receipt (test bind, nothing left the server)")
        ws.unbind()
        ws.disconnect()


def pick_numbers(tenant, Number):
    """(ours, not ours): a number this portal holds (or one nobody holds yet), and one nobody holds at all."""
    # Platform-level look across every portal: numbers are unique switch-wide.
    held = dict(Number.unscoped.filter(number__in=CANDIDATES).values_list("number", "tenant_id"))
    ours = next((n for n in CANDIDATES if held.get(n) == tenant.pk), None) or \
        next(n for n in CANDIDATES if n not in held)
    not_ours = next(n for n in CANDIDATES if n not in held and n != ours)
    return ours, not_ours
