"""Set up, and afterwards check, a real test call through this copy's voice switch.
Used by scripts/voice-test-call.sh on a test or local copy, and by the automatic checks on GitHub.

The pretend carrier and client live in their own portal ("Voice switch test") with two numbers from
Ofcom's drama range (+44 20 7946 0xxx, never given to real phones):
  442079460990  allocated to the pretend client, whose termination IP is the switch's pretend
                client on 127.0.0.1 (it answers, talks for 3 seconds and hangs up)
  442079460991  not allocated, so the switch must refuse it with SIP 404
"""
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone, dateparse

PORTAL = "Voice switch test"
ANSWERED, REFUSED = "442079460990", "442079460991"


class Command(BaseCommand):
    help = "Create the pretend carrier and client for a test call (--client-port), or check the result (--check)."

    def add_arguments(self, parser):
        parser.add_argument("--client-port", type=int, default=5092,
                            help="Port of the voice switch's pretend client on 127.0.0.1.")
        parser.add_argument("--check", metavar="SINCE",
                            help="Instead: check the call records made since this time (ISO format).")

    def handle(self, *args, **opts):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: the pretend carrier and client are refused here.")
        from core.models import Tenant
        from core.tenancy import use_tenant
        call_command("seed_lookups", verbosity=0)
        tenant, _ = Tenant.objects.get_or_create(name=PORTAL, defaults={"company_name": "Voice switch test (fake)"})
        with use_tenant(tenant):
            if opts["check"]:
                return self.verify(opts["check"])
            self.setup(opts["client_port"])
        self.stdout.write(f"ANSWERED={ANSWERED} REFUSED={REFUSED}")

    def setup(self, port):
        from core.models import Country, Currency, PaymentTerms
        from crm.models import Account, TerminationIp
        from inventory import services
        from inventory.models import BillingGroup, BillingGroupRate, Number
        terms = PaymentTerms.objects.order_by("pk").first()
        sup, _ = Account.objects.get_or_create(title="Pretend carrier", defaults={"is_supplier": True})
        cli, _ = Account.objects.get_or_create(title="Pretend client", defaults={"is_client": True})
        g, made = BillingGroup.objects.get_or_create(
            supplier=sup, title="Test calls", defaults=dict(
                routing_type="voice", country=Country.objects.get(name="United Kingdom"),
                currency=Currency.objects.get(code="GBP"), billing_increment_first=1, billing_increment_next=1))
        if made:
            BillingGroupRate.objects.create(billing_group=g, channel="voice", slot=1, payment_terms=terms,
                                            rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
        services.add_numbers(g, [ANSWERED, REFUSED])
        n = Number.objects.filter(number=ANSWERED)
        if not n.filter(allocations__channel="voice", allocations__ends_at__isnull=True).exists():
            services.allocate(n, cli, terms, channels=["voice"])
        TerminationIp.objects.filter(account=cli).delete()
        TerminationIp.objects.create(account=cli, title="Pretend client on this server", ip=f"127.0.0.1:{port}")

    def verify(self, since):
        from voice.models import Call
        start = dateparse.parse_datetime(since)
        if start is None:
            raise CommandError("--check needs a time like 2026-12-06T10:00:00Z")
        start -= timedelta(seconds=5)
        problems = []
        ok = Call.objects.filter(number_called=ANSWERED, start_stamp__gte=start).order_by("-start_stamp").first()
        if not ok:
            problems.append(f"No call record for {ANSWERED}: the switch didn't post the CDR, or didn't get the call.")
        else:
            self.stdout.write(f"{ANSWERED}: {ok.billsec}s answered, client {ok.client}, SIP {ok.sip_code}, "
                              f"cause {ok.hangup_cause}, due in {ok.due_in} {ok.currency}, due out {ok.due_out}")
            if ok.billsec < 2:
                problems.append(f"{ANSWERED} wasn't answered (billsec {ok.billsec}, cause {ok.hangup_cause}).")
            if not ok.client or ok.due_in <= 0 or ok.due_out <= 0:
                problems.append(f"{ANSWERED} wasn't routed and billed to the pretend client.")
        bad = Call.objects.filter(number_called=REFUSED, start_stamp__gte=start).order_by("-start_stamp").first()
        if not bad:
            problems.append(f"No call record for {REFUSED} (the refused call).")
        else:
            self.stdout.write(f"{REFUSED}: refused with SIP {bad.sip_code}, cause {bad.hangup_cause}")
            if bad.sip_code != 404 or bad.billsec:
                problems.append(f"{REFUSED} should be refused with SIP 404, got {bad.sip_code}.")
        if problems:
            raise CommandError("Test call failed:\n  " + "\n  ".join(problems))
        self.stdout.write("Test call passed: answered, routed, billed, and the unknown number refused with 404.")
