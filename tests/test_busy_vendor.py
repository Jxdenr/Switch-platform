"""A first-choice vendor at its speed limit: wait briefly for it instead of spilling onto the backup."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from wholesale import router as wr


class FakeLink:
    def __init__(self, vendor_id, up=True, free=True):
        self.bind = SimpleNamespace(account_id=vendor_id)
        self.can_send, self.free = up, free

    def has_capacity(self):
        return self.can_send and self.free


@override_settings(WHOLESALE_BUSY_WAIT_SECONDS=5)
class BusyVendorTests(SimpleTestCase):
    def run_once(self, links, age_secs):
        r = wr.Router()
        r.links = {i: link for i, link in enumerate(links)}
        msg = SimpleNamespace(pk=1, created_at=timezone.now() - timedelta(seconds=age_secs))
        cands = [SimpleNamespace(vendor_id=1), SimpleNamespace(vendor_id=2)]
        sent = []

        async def send(link, m, c):
            sent.append(c.vendor_id)

        async def go():
            with mock.patch.object(wr, "due_messages", mock.AsyncMock(return_value=[msg])), \
                    mock.patch.object(wr, "_plan_one", lambda m, customers, shared: cands), \
                    mock.patch.object(r, "send", send):
                await r.dispatch_once()
                await asyncio.sleep(0)
        asyncio.run(go())
        return sent

    def test_free_first_choice_is_used(self):
        self.assertEqual(self.run_once([FakeLink(1), FakeLink(2)], 0), [1])

    def test_busy_first_choice_waits_instead_of_spilling(self):
        self.assertEqual(self.run_once([FakeLink(1, free=False), FakeLink(2)], 1), [])

    def test_busy_too_long_moves_to_the_next_vendor(self):
        self.assertEqual(self.run_once([FakeLink(1, free=False), FakeLink(2)], 6), [2])

    def test_down_vendor_is_skipped_at_once(self):
        self.assertEqual(self.run_once([FakeLink(1, up=False), FakeLink(2)], 0), [2])

    @override_settings(WHOLESALE_BUSY_WAIT_SECONDS=0)
    def test_zero_wait_keeps_the_old_spill(self):
        self.assertEqual(self.run_once([FakeLink(1, free=False), FakeLink(2)], 0), [2])
