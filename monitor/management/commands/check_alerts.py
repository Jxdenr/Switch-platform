"""Check every bind and background process, and send alerts. Run with --loop as its own service."""
import logging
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
        from core.dbhealth import heal
        while True:
            try:
                heal()  # reconnect after a database restart (otherwise stuck until we restart)
                service.beat("alerts", force=True)
            except Exception as e:
                self.stderr.write(f"Database unavailable: {type(e).__name__}: {e}")
            # Each step on its own: a failure in one (say the traffic check) must not stop bind alerts.
            steps = [("Alert check", self.binds)]
            if n % 15 == 0:
                steps.append(("Traffic alert check", engine.traffic))  # drops and error spikes, for portals that asked
            if n % 60 == 0:
                steps.append(("Clearing old alerts", prune))
            if n % 5 == 0:
                from womble.services import tick
                steps.append(("Number allocations (hits, 10k blocks, daily run)", tick))
            for label, step in steps:
                try:
                    step()
                except Exception as e:  # keep checking whatever happens
                    logging.getLogger("monitor").exception("%s failed", label)
                    self.stderr.write(f"{label} failed: {type(e).__name__}: {e}")
                    if not o["loop"]:
                        raise
            if not o["loop"]:
                return
            n += 1
            time.sleep(o["every"])

    def binds(self):
        created = engine.run()
        if created:
            self.stdout.write(f"{len(created)} alert(s) sent.")
