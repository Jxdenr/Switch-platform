"""#365: one Client's HTTP endpoint that answers, but slowly (just under FORWARD_TIMEOUT), holds up every other
Client's SMS in the same forwarding pass: the worker sends one request at a time, and core.backoff.Round only
stops a partner after a network error or 25 items. 25 x 9 s = almost 4 minutes per pass for everyone else.
Rule: a partner may use at most FORWARD_PASS_BUDGET seconds (default 10) of one pass; the rest of its items
wait for the next pass."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from crm.models import Account, HttpEndpoint
from sms.models import Message
from tests.base import PortalMixin
from tests.test_client_push import world


class SlowPartnerBudget(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.other = Account.objects.create(title="Fast Client", is_client=True)
        self.slow = HttpEndpoint.objects.create(account=self.cust, title="slow", url="http://slow.test/sms")
        self.fast = HttpEndpoint.objects.create(account=self.other, title="fast", url="http://fast.test/sms")
        now = timezone.now()
        for i in range(10):
            for ep, acc in ((self.slow, self.cust), (self.fast, self.other)):
                Message.objects.create(received_at=now - timedelta(seconds=60 - i), source="447700900001",
                                       destination="447378195842", body=f"{ep.title}{i}", client=acc,
                                       supplier=self.sup, status=Message.RECEIVED, http_endpoint=ep)

    def test_slow_endpoint_uses_only_its_budget_of_a_pass(self):
        from sms.management.commands.forward_pending import Command
        clock = SimpleNamespace(now=1000.0)
        fake_time = SimpleNamespace(monotonic=lambda: clock.now, time=lambda: clock.now, sleep=lambda s: None)
        sent = []

        def forward(m):
            sent.append(m.http_endpoint_id)
            if m.http_endpoint_id == self.slow.pk:
                clock.now += 8   # answers 200, but takes 8 seconds each time
            Message.objects.filter(pk=m.pk).update(status=Message.FORWARDED)
            return True

        with mock.patch("sms.management.commands.forward_pending.forward", side_effect=forward), \
                mock.patch("core.backoff.time", fake_time, create=True):
            Command().run_once()
        self.assertEqual(sent.count(self.fast.pk), 10)
        self.assertLessEqual(sent.count(self.slow.pk), 2, "the slow Client used the whole pass")

    def test_fast_partners_are_not_limited(self):
        from sms.management.commands.forward_pending import Command
        with mock.patch("sms.management.commands.forward_pending.forward", return_value=True) as fwd:
            Command().run_once()
        self.assertEqual(fwd.call_count, 20)
