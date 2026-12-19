"""Number allocations (womble protocol) by hand. The alert checker already runs `tick` every 5 minutes."""
from django.core.management.base import BaseCommand, CommandError

from core.models import Tenant
from core.tenancy import use_tenant
from womble import services


class Command(BaseCommand):
    help = "Check for hits and run the daily Number allocations now (--daily-now) for one portal."

    def add_arguments(self, p):
        p.add_argument("--portal", required=True, help="Portal name")
        p.add_argument("--adopt", metavar="SUPPLIER",
                       help="Record numbers already allocated from this Supplier (loaded by hand) as runs.")
        p.add_argument("--daily-now", action="store_true", help="Run today's daily build now, even if it ran.")

    def handle(self, *a, **o):
        t = Tenant.objects.filter(name=o["portal"]).first()
        if not t:
            raise CommandError("No portal with that name.")
        with use_tenant(t):
            if o["adopt"]:
                from crm.models import Account
                sup = Account.objects.filter(title__iexact=o["adopt"], is_supplier=True).first()
                if not sup:
                    raise CommandError("No Supplier with that name in this portal.")
                for client, n in services.adopt(sup).items():
                    self.stdout.write(f"Adopted {n} numbers for {client}")
            hits, exp = services.check_hits()
            self.stdout.write(f"Hits: {hits}, 10k blocks opened: {exp}")
            if o["daily_now"]:
                runs, notes = services.daily_run(force=True)
                for r in runs:
                    s = services.summary(r)
                    self.stdout.write(f"Run {s['id']}: {s['client']} {s['numbers']} numbers in {s['seeds']} ranges")
                for n in notes:
                    self.stdout.write(n)
