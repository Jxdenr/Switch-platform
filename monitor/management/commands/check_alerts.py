"""Check every bind and background process, and send alerts. Run with --loop as its own service."""
import time

from django.core.management.base import BaseCommand

from monitor import engine
from monitor.events import prune
from core import monitor as service


class Command(BaseCommand):
    help = "Alert portal owners and the platform admin when binds or background processes go down."

    def add_arguments(self, p):
        p.add_argument("--loop", action="store_true", help="Keep running, checking every --every seconds.")
        p.add_argument("--every", type=int, default=60)

    def handle(self, *a, **o):
        n = 0
        if o["loop"]:
            service.started("alerts")
        while True:
            service.beat("alerts", force=True)
            try:
                created = engine.run()
                if created:
                    self.stdout.write(f"{len(created)} alert(s) sent.")
                if n % 15 == 0:
                    engine.traffic()  # traffic drops and error spikes, for portals that asked
                if n % 60 == 0:
                    prune()
            except Exception as e:  # keep checking whatever happens
                self.stderr.write(f"Alert check failed: {type(e).__name__}: {e}")
                if not o["loop"]:
                    raise
            if not o["loop"]:
                return
            n += 1
            time.sleep(o["every"])
