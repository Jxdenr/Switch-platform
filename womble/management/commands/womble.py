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
        p.add_argument("--insights", type=int, metavar="HOURS",
                       help="Print traffic insights for the last HOURS (daily run's Supplier, or --supplier).")
        p.add_argument("--supplier", help="With --insights: a Supplier name, or 'all'.")
        p.add_argument("--daily-now", action="store_true", help="Run today's daily build now, even if it ran.")

    def handle(self, *a, **o):
        t = Tenant.objects.filter(name=o["portal"]).first()
        if not t:
            raise CommandError("No portal with that name.")
        with use_tenant(t):
            if o["insights"]:
                self._insights(o)
                return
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

    def _insights(self, o):
        from datetime import timedelta

        from django.utils import timezone

        from crm.models import Account
        from womble import insights as I
        sup = services.settings_for_portal().daily_supplier
        if o["supplier"]:
            sup = None if o["supplier"].lower() == "all" else Account.objects.filter(
                title__iexact=o["supplier"], is_supplier=True).first()
            if o["supplier"].lower() != "all" and not sup:
                raise CommandError("No Supplier with that name in this portal.")
        until = timezone.now()
        r = I.traffic(sup, until - timedelta(hours=o["insights"]), until, top=15)
        w = self.stdout.write
        w(f"{r['supplier']}, last {o['insights']} h ({r['scanned']:,} SMS read)")
        for h in r["headlines"]:
            w("- " + h)
        w("\nTop apps:")
        for a in r["apps"]:
            w(f"  {a['app']:<20} {a['sms']:>8,}  {a['share_pct']:>5}%  change {a['change_pct']}")
        w("\nStrongest pairs:")
        for p in r["pairs"][:15]:
            w(f"  {p['label']:<7} {p['app']:<16} {p['country']} {p['network']:<20} {p['sms']:>7,}  lift {p['lift']}x")
        w("\nFree ranges (next sweep):")
        for g in r["free_ranges"]:
            w(f"  {g['range']}xxxxx {g['country']} {g['network']:<20} {g['sms']:>7,}  {', '.join(g['apps'])}")
