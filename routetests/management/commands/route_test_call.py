"""Place a "Place test call" route test from the command line and wait for its result.

Used by the automatic checks on GitHub (after scripts/voice-test-call.sh has set up the "Voice switch test"
portal): the voice switch calls its pretend client through the same job folder the portal's button uses.
Test and local copies only.

  manage.py route_test_call --expect answered                 # the pretend client's termination IP
  manage.py route_test_call --target 127.0.0.1:5999 --expect failed   # nothing listens there
"""
import time

from django.core.management.base import BaseCommand, CommandError

ANSWERED = "442079460990"


class Command(BaseCommand):
    help = "Place one test call from the voice switch to the pretend client and check what came back."

    def add_arguments(self, parser):
        parser.add_argument("--target", help="Call this address instead of the pretend client's termination IP.")
        parser.add_argument("--expect", choices=["answered", "failed"], required=True)
        parser.add_argument("--wait", type=int, default=90, help="Seconds to wait for the result.")

    def handle(self, *args, **opts):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: use the portal's Place test call button instead.")
        from core.models import Tenant
        from core.tenancy import use_tenant
        from crm.models import TerminationIp
        from routetests import service
        from routetests.models import RouteTest as T
        tenant = Tenant.objects.filter(name="Voice switch test").first()
        if not tenant:
            raise CommandError("Run scripts/voice-test-call.sh first: it sets up the pretend carrier and client.")
        with use_tenant(tenant):
            tip = TerminationIp.objects.filter(account__title="Pretend client").first()
            if not tip:
                raise CommandError("The pretend client has no termination IP.")
            if opts["target"]:
                tip.ip = opts["target"]  # not saved: only this test goes there
            t = service.start(None, "termination-ip", tip, ANSWERED, "447700900123", hold_seconds=5)
            end = time.time() + opts["wait"]
            while time.time() < end:
                t = service.refresh(T.objects.get(pk=t.pk))
                if not t.active and (t.cdr_at or t.state == T.FAILED):
                    break
                time.sleep(1)
            self.stdout.write(f"{t.state}: {t.headline} answer={t.answer_code or '-'} sip={t.sip_code} "
                              f"cause={t.hangup_cause or '-'} talk={t.billsec}s pdd={t.pdd_ms}ms cdr={'yes' if t.cdr_at else 'no'}")
            got = "answered" if t.outcome == "Answered" else "failed" if not t.active else "still running"
            if got != opts["expect"] or (opts["expect"] == "answered" and not t.cdr_at):
                raise CommandError(f"Expected {opts['expect']}, got {got}" + ("" if t.cdr_at else " (no call record)"))
            self.stdout.write(self.style.SUCCESS(f"OK: {got}, as expected"))
