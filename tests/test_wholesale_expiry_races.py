"""PostgreSQL concurrency regressions for #115. No sockets or external services."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from unittest import mock, skipUnless

from django.conf import settings
from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from core import tenancy
from tests.base import PortalMixin
from tests.test_wholesale import fields, world
from wholesale import engine, pdu, router
from wholesale.models import Customer, OutboundMessage as M


def sweep(tenant_id, now):
    token = tenancy.activate(tenant_id)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '2s'")
        return engine.expire_unanswered(now)
    finally:
        connections.close_all()
        tenancy.deactivate(token)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class ExpiryRaces(PortalMixin, TransactionTestCase):
    def setUp(self):
        world(self, balance="100")
        self.cust.charge_on = Customer.DELIVERED
        self.cust.save(update_fields=["charge_on"])

    def race(self, receipt):
        with ThreadPoolExecutor(max_workers=1) as pool:
            for n in range(1, 51):
                msg = engine.accept(self.cust_acc, fields()).message
                key = f"race{n}"
                args = (msg.pk, self.v1.pk, self.b1.pk, key, Decimal("0.010"))
                now = timezone.now()
                if receipt:
                    router._accepted(*args)
                    M.objects.filter(pk=msg.pk).update(
                        submitted_at=now - timedelta(hours=settings.WHOLESALE_DLR_TIMEOUT_HOURS + 1))
                else:
                    now += timedelta(seconds=settings.WHOLESALE_QUEUE_TIMEOUT + 1)
                # Leave the real answer uncommitted. A plain SELECT sees the stale
                # candidate; the sweep must skip the locked row without refunding it.
                with transaction.atomic():
                    if receipt:
                        rec = pdu.parse_receipt(4, f"id:{key} stat:DELIVRD err:000".encode(), {})
                        engine.vendor_receipt(self.v1.pk, self.b1.pk, rec)
                    else:
                        router._accepted(*args)
                    self.assertEqual(pool.submit(sweep, self.tenant.pk, now).result(timeout=10), 0)
                msg.refresh_from_db()
                self.cust.refresh_from_db()
                self.assertEqual(msg.status, M.DELIVERED if receipt else M.SUBMITTED)
                self.assertEqual(msg.charged, Decimal("0.030"))
                spent = Decimal("0.030") * n
                self.assertEqual(self.cust.balance, Decimal("100") - spent)
                self.assertEqual(engine.usage(self.cust_acc, msg.created_at), (n, spent))

    def test_receipt_wins_over_expiry(self):
        self.race(receipt=True)

    def test_acceptance_wins_over_queue_timeout(self):
        self.race(receipt=False)

    def test_failed_sweep_rolls_back_refund_and_late_receipt_settles_once(self):
        msg = engine.accept(self.cust_acc, fields()).message
        router._accepted(msg.pk, self.v1.pk, self.b1.pk, "late115", Decimal("0.010"))
        now = timezone.now()
        M.objects.filter(pk=msg.pk).update(
            submitted_at=now - timedelta(hours=settings.WHOLESALE_DLR_TIMEOUT_HOURS + 1))

        def check(status, charge):
            msg.refresh_from_db()
            self.cust.refresh_from_db()
            self.assertEqual((msg.status, msg.charged), (status, charge))
            self.assertEqual(self.cust.balance, Decimal("100") - charge)
            self.assertEqual(engine.usage(self.cust_acc, msg.created_at), (1, charge))

        # The refund has been written but the message update has not. A failure
        # here must roll back both the account and the associated usage counters.
        with mock.patch.object(engine, "_queue_dlr", side_effect=RuntimeError("synthetic stop")):
            with self.assertRaisesRegex(RuntimeError, "synthetic stop"):
                engine.expire_unanswered(now)
        check(M.SUBMITTED, Decimal("0.030"))
        self.assertEqual(engine.expire_unanswered(now), 1)
        check(M.UNKNOWN, Decimal("0"))
        self.assertEqual(engine.expire_unanswered(now), 0)
        rec = pdu.parse_receipt(4, b"id:late115 stat:DELIVRD err:000", {})
        for _ in range(2):
            engine.vendor_receipt(self.v1.pk, self.b1.pk, rec)
            check(M.DELIVERED, Decimal("0.030"))
            self.assertFalse(msg.no_receipt)

    def test_submit_lease_survives_router_restart_and_then_expires(self):
        msg = engine.accept(self.cust_acc, fields()).message
        now = timezone.now()
        deadline = now + timedelta(seconds=settings.WHOLESALE_QUEUE_TIMEOUT)
        dispatch = deadline - timedelta(milliseconds=100)
        with mock.patch.object(router.timezone, "now", return_value=dispatch):
            self.assertTrue(router._claim_submit(msg.pk))
            self.assertFalse(router._claim_submit(msg.pk))
            router._hold([msg.pk])
        # Neither the sweep nor a restarted router has the first worker's memory.
        during = deadline + timedelta(seconds=router.SUBMIT_TIMEOUT)
        self.assertEqual(engine.expire_unanswered(during), 0)
        with mock.patch.object(router.timezone, "now", return_value=during):
            self.assertEqual(router._due_messages([]), [])
        msg.refresh_from_db()
        self.assertEqual((msg.status, msg.charged), (M.QUEUED, Decimal("0.030")))
        self.assertEqual(engine.expire_unanswered(during + timedelta(seconds=20)), 1)
        msg.refresh_from_db()
        self.assertEqual((msg.status, msg.charged), (M.REJECTED, 0))
        self.assertFalse(router._claim_submit(msg.pk))
