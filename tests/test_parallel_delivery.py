"""#372: HTTP delivery serves different partners side by side, one request at a time per partner, in order."""
import threading
import time
from datetime import timedelta
from unittest import mock

from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.backoff import Round, deliver
from crm.models import Account, HttpEndpoint
from sms.models import Message
from tests.base import PortalMixin
from tests.test_client_push import world


class DeliverHelper(TransactionTestCase):
    """Outside a transaction, like the real worker."""

    def test_partners_side_by_side_each_in_order(self):
        items = [(p, i) for i in range(3) for p in "abc"]   # fair order: a0 b0 c0 a1 b1 c1 ...
        seen, lock, busy = {}, threading.Lock(), {}

        def send(item):
            p, i = item
            with lock:
                self.assertFalse(busy.get(p), f"two requests in flight for partner {p}")
                busy[p] = True
            time.sleep(0.2)
            with lock:
                busy[p] = False
                seen.setdefault(p, []).append(i)
            return False

        t0 = time.monotonic()
        sent = deliver(items, lambda it: it[0], send, Round(budget=60), workers=4)
        took = time.monotonic() - t0
        self.assertEqual(sent, 9)
        self.assertEqual(seen, {"a": [0, 1, 2], "b": [0, 1, 2], "c": [0, 1, 2]})
        self.assertLess(took, 1.2, "three partners of 0.6 s each should take about 0.6 s together, not 1.8 s")

    def test_network_failure_still_stops_that_partner(self):
        items = [(p, i) for i in range(3) for p in "ab"]
        sent = []

        def send(item):
            sent.append(item)
            return item[0] == "a"   # partner a's server is down
        deliver(items, lambda it: it[0], send, Round(budget=60), workers=4)
        self.assertEqual([i for p, i in sent if p == "a"], [0])
        self.assertEqual(sorted(i for p, i in sent if p == "b"), [0, 1, 2])

    def test_one_worker_keeps_the_fair_order(self):
        items = [(p, i) for i in range(2) for p in "ab"]
        sent = []
        deliver(items, lambda it: it[0], lambda it: sent.append(it), Round(budget=60), workers=1)
        self.assertEqual(sent, items)


class SmsForwardingInParallel(PortalMixin, TransactionTestCase):
    def setUp(self):
        world(self)
        now = timezone.now()
        self.eps = []
        for n in range(3):
            acc = self.cust if n == 0 else Account.objects.create(title=f"Client {n}", is_client=True)
            ep = HttpEndpoint.objects.create(account=acc, title=f"ep{n}", url=f"http://c{n}.test/sms")
            self.eps.append(ep)
            for i in range(2):
                Message.objects.create(received_at=now - timedelta(seconds=30 - i), source="447700900001",
                                       destination="447378195842", body=f"{n}-{i}", client=acc, supplier=self.sup,
                                       status=Message.RECEIVED, http_endpoint=ep)

    @override_settings(FORWARD_WORKERS=4)
    def test_three_clients_forwarded_side_by_side(self):
        from sms.management.commands.forward_pending import Command
        order = []

        def forward(m):
            time.sleep(0.2)
            order.append(m.body)
            Message.objects.filter(pk=m.pk).update(status=Message.FORWARDED)
            return True

        t0 = time.monotonic()
        with mock.patch("sms.management.commands.forward_pending.forward", side_effect=forward):
            Command().run_once()
        took = time.monotonic() - t0
        self.assertEqual(sorted(order), ["0-0", "0-1", "1-0", "1-1", "2-0", "2-1"])
        for n in range(3):
            self.assertLess(order.index(f"{n}-0"), order.index(f"{n}-1"))
        self.assertEqual(Message.objects.filter(status=Message.FORWARDED).count(), 6)
        self.assertLess(took, 1.0, "6 SMS to 3 Clients at 0.2 s each should take about 0.4 s, not 1.2 s")
