"""Run the wholesale router: vendor binds, sending, failover, receipts. Run exactly one copy."""
import asyncio
import logging

from django.conf import settings
from django.core.management.base import BaseCommand

from core import monitor
from wholesale.models import VendorBind
from wholesale.router import Router


class Command(BaseCommand):
    help = "Bind to vendors, send queued wholesale traffic and take in delivery receipts."

    def handle(self, *a, **o):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
        from monitor.events import record
        for b in VendorBind.objects.filter(bound=True):
            record("vendor_bind", b, "down", "Our outbound router restarted, so it reconnects to every vendor.")
        VendorBind.objects.update(bound=False)

        async def main():
            await Router(db_processes=settings.WHOLESALE_ROUTER_DB_PROCESSES).start()
            asyncio.get_running_loop().create_task(monitor.beat_forever("router"))
            await asyncio.Event().wait()

        asyncio.run(main())
