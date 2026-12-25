"""Capacity work (Dec 2026): what makes the switch faster must not change what it does.

The load itself is measured with `manage.py load_test` (docs/capacity.md); these check the pieces."""
import asyncio
from decimal import Decimal

from django.test import SimpleTestCase, TestCase, override_settings

from core import hotcache, tenancy
from core.dbpool import DbPool
from crm.models import Account
from tests.base import PortalMixin, make_portal
from tests.test_wholesale import fields, world
from wholesale import engine, router as wr
from wholesale.models import BuyRate, OutboundMessage as M, RoutePlan, RouteEntry, Vendor, VendorBind


def _double(x):
    return x * 2


class DbPoolTests(SimpleTestCase):
    def test_without_processes_runs_on_the_helper_thread(self):
        self.assertEqual(asyncio.run(DbPool(0).run(_double, 21)), 42)


class HotCacheTests(SimpleTestCase):
    def setUp(self):
        hotcache.clear()

    @override_settings(HOT_CACHE_SECONDS=5)
    def test_kept_per_portal(self):
        calls = []

        def load():
            calls.append(1)
            return len(calls)

        with tenancy.use_tenant(1):
            self.assertEqual(hotcache.cached("x", "k", load), 1)
            self.assertEqual(hotcache.cached("x", "k", load), 1)  # kept
        with tenancy.use_tenant(2):
            self.assertEqual(hotcache.cached("x", "k", load), 2)  # another portal never sees portal 1's answer

    @override_settings(HOT_CACHE_SECONDS=0)
    def test_off_reads_every_time(self):
        calls = []
        hotcache.cached("x", "k", lambda: calls.append(1))
        hotcache.cached("x", "k", lambda: calls.append(1))
        self.assertEqual(len(calls), 2)


class BatchPlanTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)

    def queued(self, n=3):
        return [engine.accept(self.cust_acc, fields()).message for _ in range(n)]

    def test_batch_gives_each_message_the_same_plan_as_alone(self):
        msgs = self.queued()
        batch = wr._plan_batch(msgs)
        for m, plan in zip(msgs, batch):
            self.assertEqual([c.vendor_id for c in plan], [c.vendor_id for c in wr._plan_for(m)])
        self.assertEqual([c.vendor_id for c in batch[0]], [self.v1.pk, self.v2.pk])  # cheapest first
        batch[0].pop()
        self.assertEqual(len(batch[1]), 2)  # messages don't share one list

    def test_vendors_already_tried_are_skipped(self):
        m = self.queued(1)[0]
        engine.vendor_failed(m.pk, self.v1.pk, self.b1.pk, "refused")
        m.refresh_from_db()
        self.assertEqual([c.vendor_id for c in wr._plan_batch([m])[0]], [self.v2.pk])

    def test_split_mode_draws_per_message(self):
        plan = RoutePlan.objects.create(title="Split", mode="split")
        for v in (self.v1, self.v2):
            RouteEntry.objects.create(plan=plan, vendor=v, share=50)
        self.cust.route_plan = plan
        self.cust.save()
        firsts = {wr._plan_batch(self.queued(1))[0][0].vendor_id for _ in range(30)}
        self.assertEqual(firsts, {self.v1.pk, self.v2.pk})

    def test_only_the_messages_own_portal_routes_are_used(self):
        """The router runs for every portal. A customer with no route plan used to be offered every portal's
        Clients, because its plan was worked out outside any one portal."""
        msg = self.queued(1)[0]
        other = make_portal("Other portal")
        with tenancy.use_tenant(other):
            cheap = Account.objects.create(title="Someone else's route", client_kind="route")
            Vendor.objects.create(account=cheap)
            BuyRate.objects.create(account=cheap, country=self.uk, rate=Decimal("0.001"))
            VendorBind.objects.create(account=cheap, title="theirs", host="127.0.0.1", port=1, username="o", password="pw")
        with tenancy.all_tenants():
            plan = wr._plan_batch([M.unscoped.get(pk=msg.pk)])[0]
        self.assertNotIn(cheap.pk, [c.vendor_id for c in plan])
        self.assertEqual([c.vendor_id for c in plan], [self.v1.pk, self.v2.pk])

    def test_hold_moves_waiting_messages_back(self):
        msgs = self.queued(2)
        wr._hold([msgs[0].pk])
        due = [m.pk for m in wr._due_messages([])]
        self.assertEqual(due, [msgs[1].pk])


class ReceiptsToCustomersTests(PortalMixin, TestCase):
    def test_due_receipts_are_claimed_in_one_go_and_only_once(self):
        world(self)
        msgs = [engine.accept(self.cust_acc, fields()).message for _ in range(5)]
        for m in msgs:
            engine.vendor_accepted(m.pk, self.v1.pk, self.b1.pk, f"id{m.pk}", Decimal("0.01"))
            engine.vendor_receipt(self.v1.pk, self.b1.pk, {"id": f"id{m.pk}", "stat": "DELIVRD", "err": "000",
                                                           "network_error": "", "done_at": None, "raw": "x"})
        first = engine.due_dlrs(self.cust_acc.pk, limit=3)
        second = engine.due_dlrs(self.cust_acc.pk, limit=10)
        self.assertEqual(len(first), 3)
        self.assertEqual(len(second), 2)
        self.assertFalse({m.pk for m in first} & {m.pk for m in second})
        self.assertEqual(M.objects.filter(dlr_state=M.DLR_SENDING, dlr_attempts=1).count(), 5)


class LateAnswersDontStopDeliveries(SimpleTestCase):
    """Found by the load test: once one receipt went unanswered for 30 s, every later delivery round for that
    connection crashed while tidying the list of late answers, so it never got another SMS or receipt."""

    def test_round_still_runs_with_late_answers_waiting(self):
        from types import SimpleNamespace
        from sms import smpp_server as ss
        writer = SimpleNamespace(get_extra_info=lambda k: ("192.0.2.1", 1))
        s = ss.Session(SimpleNamespace(), None, writer)
        # (kind, key, when we gave up): longer ago than LATE_ANSWER_SECONDS even on a machine just booted
        s.late = {7: ("dlr", 42, -ss.LATE_ANSWER_SECONDS - 1.0)}
        s.user = None
        self.assertFalse(asyncio.run(s.deliver_pending()))
        self.assertEqual(s.late, {})  # old enough: forgotten
