"""Push received SMS to client endpoints, retrying failures with back-off.
Run as a long-lived worker: `manage.py forward_pending --loop`."""
import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from sms.models import Message
from sms.parts import deliverable, sms_ready
from sms.routing import forward

logger = logging.getLogger("sms.worker")


class Command(BaseCommand):
    help = "Forward received and failed messages to client HTTP endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running, polling every second.")

    def handle(self, *args, **opts):
        from core import monitor
        if opts["loop"]:
            monitor.started("worker")
        from core.dbhealth import heal
        while True:
            try:
                heal()  # reconnect after a database restart (otherwise stuck until we restart)
                n = self.run_once()
            except Exception:
                if not opts["loop"]:
                    raise
                logger.exception("Forwarding loop failed; trying again in 5 seconds")
                time.sleep(5)
                continue
            if opts["loop"]:
                monitor.beat("worker")
            if not opts["loop"]:
                self.stdout.write(f"Processed {n} messages.")
                return
            if not n:
                time.sleep(1)

    def run_once(self):
        now = timezone.now()
        # back-off: wait 2^attempts minutes between retries (in the query, so waiting failures can't
        # hide newer SMS behind them)
        qs = (Message.objects.filter(http_endpoint__isnull=False, forward_attempts__lt=settings.FORWARD_MAX_ATTEMPTS)
              .filter(Q(status=Message.RECEIVED) | Q(status=Message.FAILED)).filter(deliverable(now))
              .filter(sms_ready(now)).select_related("http_endpoint"))
        from core.backoff import Round, fair
        qs = fair(qs, "http_endpoint_id", "received_at")  # every Client's URL gets a turn
        rnd = Round()
        done = 0
        for m in qs:
            if rnd.skip(m.http_endpoint_id):
                continue  # this Client's server is down or busy: their SMS wait, everyone else's go
            try:
                ok = forward(m)
                # A network failure or "slow down" (429): the rest of this Client's SMS wait for the next pass.
                rnd.done(m.http_endpoint_id, not ok and ((m.client_code or "").startswith("net:")
                                                         or m.client_code == "http:429"))
            except Exception:  # one bad message must not stop the others (or the receipts below)
                logger.exception("Forwarding SMS %s failed", m.pk)
                Message.objects.filter(pk=m.pk).update(status=Message.FAILED, forward_attempts=m.forward_attempts + 1,
                                                       last_attempt_at=now)
            done += 1
        from crm.notify import push_notifications
        from sms.expiry import expire_waiting
        from wholesale.engine import push_http_dlrs, push_http_replies
        # Each on its own: a failure in one must not stop the others.
        for step in (push_http_dlrs, push_http_replies, push_notifications, expire_waiting):
            try:
                done += step()
            except Exception:
                logger.exception("%s failed", getattr(step, "__name__", step))
        return done

