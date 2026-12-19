"""Read-only operator audit for legacy voice origination conflicts."""
from django.core.management.base import BaseCommand
from django.db.models import Count

from crm.models import OriginationIp


class Command(BaseCommand):
    help = "List voice origination IPs assigned to more than one portal."

    def handle(self, **options):
        # Platform-wide audit: count portals, never expose account or portal names.
        conflicts = (OriginationIp.unscoped.values("ip")
                     .annotate(portals=Count("tenant_id", distinct=True))
                     .filter(portals__gt=1).order_by("ip"))
        for row in conflicts:
            self.stdout.write(f"{row['ip']} ({row['portals']} portals)")
        self.stdout.write(f"Conflicting IPs: {len(conflicts)}")
