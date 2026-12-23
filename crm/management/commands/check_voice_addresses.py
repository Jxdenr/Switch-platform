"""Read-only audit (#355): voice addresses saved before the live rule that point inside our own network."""
from django.core.management.base import BaseCommand

from core.environment import voice_address_problem
from crm.models import OriginationIp, TerminationIp
from voice.models import IvrOption


class Command(BaseCommand):
    help = ("List Client termination IPs, IVR SIP targets and Supplier origination IPs that point inside our own "
            "network or at this switch (live rule, #355). Lists only; changes nothing.")

    def handle(self, **options):
        found = 0
        rows = [("termination", r.pk, r.tenant_id, r.ip) for r in TerminationIp.unscoped.all()]
        rows += [("origination", r.pk, r.tenant_id, r.ip) for r in OriginationIp.unscoped.all()]
        rows += [("ivr-sip", r.pk, r.tenant_id, r.target_address)
                 for r in IvrOption.unscoped.filter(action=IvrOption.SIP)]
        for kind, pk, tenant_id, address in rows:
            if voice_address_problem(address):
                found += 1
                self.stdout.write(f"{kind} id {pk} (portal {tenant_id}): {address}")
        self.stdout.write(f"Addresses inside our network: {found}")
